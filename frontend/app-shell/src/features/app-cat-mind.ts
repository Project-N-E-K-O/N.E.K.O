/**
 * app-cat-mind.js - observation runtime for the cat idle state machine.
 *
 * This runtime observes current cat-form facts and action results. The
 * selector issues a DOM-free action request on its queued decision turn;
 * the renderer-side adapter remains the only code that starts a runner. This
 * module never alters existing triggers or writes DOM. The separate
 * app-cat-mind-debug module owns opt-in visual debugging.
 */
type CatTier = 'cat1' | 'cat2' | 'cat3';
type Tier = CatTier | 'none';
type Entry = 'manual' | 'auto';
type MindFields = { satiety: number; energy: number; interaction_need: number };
type Emotions = { happy: number; angry: number; sad: number };
type Mood = keyof Emotions;
type Appearance = { name: Mood; sadVariant: '' | 'cry' | 'sad_2' | 'sad' };
type Rect = { left: number; top: number; width: number; height: number };
type Cooldown = { startedAt: number; requestId: string; fullCooldownMs: number };
type CooldownOptions = { prune?: boolean };
type Intent = { level: number; updatedAt: number; reason: string };
type InteractionDose = { awake: number; resting: number; awakeCost?: number; restingCost?: number };
type TierNeeds = {
    rest: number; satiety: number; energy: number; interaction: number;
    comfort: number; halfLifeMinutes: number;
};
type IdlePolicy = { tickChance: number; cooldownMs: number };
type JsonValue = string | boolean | number | null | JsonValue[] | { [key: string]: JsonValue };

// Renderer reports and runner acknowledgments arrive independently. A report
// may contain only the fields for its event; sanitize before storing it.
interface Report extends Partial<Rect> {
    type?: string;
    timestamp?: number;
    tier?: string;
    source?: string;
    reason?: string;
    entry?: string;
    active?: boolean;
    mode?: string;
    visible?: boolean;
    heartbeat?: boolean;
    minimized?: boolean;
    available?: boolean;
    lifecycleSequence?: number;
    screenRect?: Partial<Rect>;
    resizeActive?: boolean;
    dragging?: boolean;
    dragCancelled?: boolean;
    rapidDrag?: boolean;
    sourceType?: string;
    sessionId?: string;
    activityId?: string;
    requestId?: string;
    runId?: string;
    actionId?: string;
    action?: string;
    status?: string;
    result?: string;
    completed?: boolean;
    cancelled?: boolean;
    interruptedYarn?: boolean;
    userInitiated?: boolean;
    startedFarFromCat?: boolean;
    endedNearCat?: boolean;
    playable?: boolean;
    startDistanceToCatPx?: number;
    endDistanceToCatPx?: number;
    directApproachDistancePx?: number;
    movementThresholdPx?: number;
    pathDistancePx?: number;
    movedDistancePx?: number;
    distancePx?: number;
    displacementPx?: number;
    elapsedMs?: number;
    durationMs?: number;
    plannedDurationMs?: number;
    playbackProgress?: number;
    startupDefaultForm?: string;
    autoGoodbye?: boolean;
    lastInteractionAt?: number;
    returnCommitted?: boolean;
    returnSource?: string;
    discardReturnSummary?: boolean;
    preserveVisualTierCountdown?: boolean;
    detail?: Report;
    [key: string]: unknown;
}
interface Observation {
    type: string;
    source: string;
    tier: Tier;
    timestamp: number;
    detail: Report;
}
interface InteractionGesture {
    activityId: string;
    startedAt: number;
    tier: Tier;
    movementConfirmed: boolean;
    interruptedYarn: boolean;
    rapidApplied: boolean;
    entryEnergyExcess?: number;
}
interface ActionIdentity { actionId: string; requestId: string; runId?: string }
interface ActionRequest extends ActionIdentity {
    tier: Tier;
    source: string;
    timestamp: number;
    acceptedAt?: number;
    detail: { triggerTypes: string[]; score: number | null };
}
interface ActiveAction extends ActionIdentity {
    tier: Tier;
    source: string;
    startedAt: number;
    runId: string;
}
type ActionTrace = Partial<ActionRequest & ActiveAction> & { state?: string; reason?: string };
interface ProtocolFailure extends ActionIdentity {
    type: 'result_before_started' | 'accepted_not_started_timeout' | 'request_unacknowledged_timeout';
    timestamp: number;
    result?: string;
}
interface Scheduler {
    queued: boolean;
    pendingTriggers: string[];
    deferredTriggers: string[];
    providerRecheckNeeded: boolean;
    lastEvaluatedAt: number;
    pendingActionRequest: ActionRequest | null;
    activeAction: ActiveAction | null;
    actionCooldowns: Record<string, Cooldown>;
    postActionSettle: ActionIdentity | null;
    lastIgnoredActionResult: (ActionIdentity & { result: string; reason: string; timestamp: number }) | null;
    lastProtocolFailure: ProtocolFailure | null;
}
interface Candidate {
    actionId: string;
    score: number | null;
    baseScore: number | null;
    threshold: number | null;
    needSurplus: number | null;
    needContribution: number | null;
    cadenceAdjustment: number | null;
    cadenceCurveProgress: number | null;
    cadenceCurveFactor: number | null;
    intentLevel: number | null;
    intentContribution: number | null;
    intentCurveFactor: number | null;
    intentReason: string;
    eligibilityScore: number | null;
    cooldownApplied: boolean;
    cooldownSortRank: number;
    cooldownRemainingMs: number;
    cooldownRecoveryFactor: number;
    cooldownCurveFactor: number;
    allowed: boolean;
    reason: string;
    providerDetail: Record<string, unknown>;
}
type DebugCandidate = {
    [K in keyof Candidate]?: Candidate[K] extends number ? number | null : Candidate[K];
};
interface Decision {
    trigger: string;
    triggerTypes?: string[];
    outcome: string;
    reason: string;
    timestamp: number;
    gates?: RuntimeGates;
    candidates: DebugCandidate[];
    request?: ActionTrace | null;
    execution?: ActionTrace | null;
}
interface RuntimeGates {
    returnPending?: boolean;
    dragPending?: boolean;
    dragging?: boolean;
    transitionActive?: boolean;
    activeIndependentAction?: boolean;
    returnBallVisible?: boolean;
    validCatRuntime?: boolean;
    chatSurfaceDragging?: boolean;
    yarnDragActive?: boolean;
    yarnSettling?: boolean;
    edgePeekActive?: boolean;
    cat1PositionPresentationBusy?: boolean;
}
interface ActionProviders {
    watchRest?(onChange: () => void): () => void;
    isResting?(tier: Tier): boolean;
    getRuntimeGateSnapshot?(): RuntimeGates | null;
    dryRun?(action: string, options: { source: string }): {
        allowed?: boolean; reason?: string; detail?: unknown;
    } | null;
}
type ActiveChapter = { interactionSeen: boolean; activityKinds: string[] };
interface EpisodeAccumulator {
    activeChapter: ActiveChapter;
    lastRest: { hadActivityBeforeRest: boolean; highlight: string | null } | null;
}
type Episode = { kind: 'activity' | 'rest_after_activity' | 'rested'; highlight?: string };
type ReturnSummary = { duration_seconds: number; entry: Entry; final_tier: Tier; episode?: Episode };
interface Clock {
    timer: number;
    generation: number;
    lastTickAt: number;
    needsAt: number;
    restCheckedAt: number;
    resting: boolean;
    stopRestWatch: (() => void) | null;
    lastUserInteractionAt: number;
    lastActionStartedAt: number;
    lastConfirmedActionStartedAt: number;
    dragInterruptionRecoveryActive: boolean;
}
interface RuntimeState {
    active: boolean;
    tier: Tier;
    entry: Entry | null;
    enteredAt: number;
    updatedAt: number;
    sequence: number;
    fields: MindFields;
    emotions: {
        read(timestamp: number): Emotions;
        appearance(values: Emotions): Appearance;
        apply(timestamp: number, delta: Emotions): 'angry' | 'sad' | 'calm' | '';
        idleMoodUntil(): number;
    };
    hiss: {
        record(at: number, bodyInput: boolean, provocation: boolean): boolean;
        clearInputs(): void;
        started(): void;
    };
    recentEvents: Array<Readonly<Observation & { seq: number; category: string }>>;
    recentCatInteractionTimes: number[];
    seenEventKeys: string[];
    settledPlayKeys: Set<string>;
    actionIntentEvidence: Record<string, Intent>;
    accountedPhysicalActivityIds: string[];
    accountedInteractionActivityIds: string[];
    interactionGesture: InteractionGesture | null;
    lastChatMinimizedRect: Rect | null;
    lastChatMinimizedState: boolean | null;
    lastChatIdleDocked: boolean;
    lastCompactSurfaceSignature: string;
    lastHoverScheduledAt: number;
    returnSummaryDraft: ReturnSummary | null;
    returnEpisodeAccumulator: EpisodeAccumulator;
    lastDecision: Decision | null;
    scheduler: Scheduler;
    clock: Clock;
    lastResetReason: string;
}
interface MindSnapshot {
    active: boolean;
    entry: Entry | null;
    tier: Tier;
    enteredAt: number;
    updatedAt: number;
    durationSeconds: number;
    fields: MindFields | null;
    emotions: Emotions;
    appearance: Appearance;
    recentEventCount: number;
    recentCatInteractionTimes: number[];
    pendingActionRequest: ActionRequest | null;
    activeAction: ActiveAction | null;
    actionCooldowns: Record<string, Cooldown | null>;
    clock: Pick<Clock, 'lastTickAt' | 'lastUserInteractionAt' | 'lastActionStartedAt'
        | 'lastConfirmedActionStartedAt' | 'dragInterruptionRecoveryActive'>;
    lastResetReason: string;
    returnSummaryDraft: ReturnSummary | null;
}
type SchedulerSnapshot = Partial<Omit<Scheduler, 'actionCooldowns'> & Pick<MindSnapshot, 'actionCooldowns'>>;
interface DebugSnapshot {
    state: MindSnapshot;
    clock: Partial<Clock>;
    scheduler: SchedulerSnapshot;
    lastDecision: Decision | null;
}
interface DebugDetail extends Partial<ActionIdentity> {
    observation?: Observation;
    decision?: Decision | null;
    source?: string;
    velocityChange?: number;
}
interface MindApi {
    getState(snapshotAt?: number): MindSnapshot;
    getRecentEvents(): RuntimeState['recentEvents'];
    settleBodyActivity(report: Report & { startedAt: number; kind: string }): void;
    getAppearanceState(): Appearance;
    recordCatImpact(velocityChange: number): void;
    recordYarnInteraction(interrupted: boolean, timestamp?: number): void;
    recordCatBodyPoke(): boolean;
    confirmCatHissPlayback(): void;
    getReturnSummaryDraft(): ReturnSummary | null;
    consumeReturnSummaryDraft(): ReturnSummary | null;
    getDebugSnapshot(): DebugSnapshot;
    getDebugTimeline(): readonly object[];
    exportDebugTimeline(): string;
    clearDebugTimeline(): boolean;
    recordDecision(decision: Decision): Decision | null;
    acknowledgeActionRequest(detail: Report): boolean;
    observe(payload: Report): Observation | null;
    reset(reason?: string): MindSnapshot;
}

declare const window: Pick<Window, 'location' | 'localStorage' | 'setTimeout' | 'clearTimeout'
    | 'setInterval' | 'clearInterval' | 'dispatchEvent'> & {
    addEventListener(name: string, listener: (event: CustomEvent<Report>) => void): void;
    __NEKO_CAT_MIND_DEBUG__?: unknown;
    NekoCatMindActionProviders?: ActionProviders;
    AvatarRuntimeHost?: { getWorkPose?(): unknown };
    nekoAutoGoodbye?: { getState?(): { lastInteractionAt?: number } };
    NekoCatMindContract: {
        EVENT_NAMES: Readonly<Record<string, string>>;
        TIERS: Readonly<Record<string, CatTier>>;
        ACTION_IDS: Readonly<Record<string, string>>;
        OBSERVATION_TYPES: Readonly<Record<string, string>>;
        isDebugEnabled(): boolean;
    };
    nekoCatMind: Readonly<MindApi>;
};

export function init(): void {
    'use strict';

    // Action result is consumed as observation feedback from existing avatar
    // action runners.
    var EVENT_NAMES = Object.freeze({
        OBSERVATION: 'neko:cat-mind:observation',
        STATE_CHANGE: 'neko:cat-mind:state-change',
        EMOTION_FEEDBACK: 'neko:cat-mind:emotion-feedback',
        INTERACTION_RESET: 'neko:cat-mind:interaction-reset',
        ACTION_REQUEST: 'neko:cat-mind:action-request',
        ACTION_RESULT: 'neko:cat-mind:action-result',
        RETURN_SUMMARY: 'neko:cat-mind:return-summary',
        CAT_LOCAL_ACTIVE_CHANGE: 'neko:cat-local-active-change',
    });

    // Debug visibility is deliberately separate from Cat Mind operation:
    // Cat Mind always owns its scheduler while the inspector remains opt-in.
    var DEBUG_SETTING_KEY = 'neko.catMind.debug';
    var DEBUG_QUERY_PARAM = 'cat_mind_debug';

    var OBSERVATION_PAYLOAD_FIELDS = Object.freeze([
        'type',
        'source',
        'tier',
        'timestamp',
        'detail',
    ]);

    var TIERS = Object.freeze({
        CAT1: 'cat1',
        CAT2: 'cat2',
        CAT3: 'cat3',
    });

    var ACTION_IDS = Object.freeze({
        CAT1_SOCIAL_PING: 'cat1_social_ping',
        CAT1_EAT_SNACK: 'cat1_eat_snack',
        CAT1_SMALL_MOVE: 'cat1_small_move',
        CAT1_PLAY_YARN: 'cat1_play_yarn',
        CAT1_IDLE_RANDOM: 'cat1_idle_random',
        CAT2_IDLE_RANDOM: 'cat2_idle_random',
        CAT3_IDLE_RANDOM: 'cat3_idle_random',
        CAT2_NAP_FEEDBACK: 'cat2_nap_feedback',
        CAT3_SLEEP_FEEDBACK: 'cat3_sleep_feedback',
        QUIET: 'quiet',
        STAY_IDLE: 'stay_idle',
    });

    // Return memory is intentionally smaller than recentEvents. It only keeps
    // the last trustworthy activity/rest chapter and never participates in
    // scoring, cooldowns, providers, or desktop bridges.
    var RETURN_EPISODE_ACTIVITY_ORDER: readonly string[] = Object.freeze([
        ACTION_IDS.CAT1_SOCIAL_PING,
        ACTION_IDS.CAT1_EAT_SNACK,
        ACTION_IDS.CAT1_SMALL_MOVE,
        ACTION_IDS.CAT1_PLAY_YARN,
    ]);
    var RETURN_EPISODE_HIGHLIGHTS: Readonly<Record<string, string>> = Object.freeze({
        cat1_social_ping: 'social_ping',
        cat1_eat_snack: 'ate_snack',
        cat1_small_move: 'small_move',
        cat1_play_yarn: 'played_yarn',
    });

    var OBSERVATION_TYPES = Object.freeze({
        CAT_ENTERED: 'cat_entered',
        CAT_ELAPSED: 'cat_elapsed',
        INACTIVE_ELAPSED: 'inactive_elapsed',
        SINCE_LAST_ACTION: 'since_last_action',
        DRAG_START: 'drag_start',
        DRAG_END: 'drag_end',
        DRAG_CANCELLED: 'drag_cancelled',
        RAPID_DRAG: 'rapid_drag',
        CAT_HOVER_REACTION: 'cat_hover_reaction',
        CAT_LOCAL_TEXT_RECEIVED: 'cat_local_text_received',
        GLOBAL_USER_ACTIVITY: 'global_user_activity',
        THOUGHT_BUBBLE_POP: 'thought_bubble_pop',
        RETURN_CLICK: 'return_click',
        TIER_CHANGED: 'tier_changed',
        TIER_DEMOTED_BY_DRAG: 'tier_demoted_by_drag',
        CHAT_MINIMIZED_VISIBLE: 'chat_minimized_visible',
        CHAT_MINIMIZED_MOVED_FAR: 'chat_minimized_moved_far',
        CHAT_YARN_DRAG_COMPLETED: 'chat_yarn_drag_completed',
        CHAT_COMPACT_SURFACE_VISIBLE: 'chat_compact_surface_visible',
        CHAT_EXPANDED: 'chat_expanded',
        CHAT_IDLE_DOCKED_NEAR_CAT: 'chat_idle_docked_near_cat',
        DESKTOP_OCCLUSION_OR_LAYER_CHANGE: 'desktop_occlusion_or_layer_change',
        CAT1_WALK_DONE_NEAR_CHAT: 'cat1_walk_done_near_chat',
        CAT1_STRETCH_DONE_NEAR_CHAT: 'cat1_stretch_done_near_chat',
        CAT1_LOCAL_PLAY_DONE: 'cat1_local_play_done',
        CAT1_LOCAL_PLAY_CANCELLED: 'cat1_local_play_cancelled',
        CAT1_COMPACT_TOP_EDGE_DONE: 'cat1_compact_top_edge_done',
        CAT1_COMPACT_TOP_EDGE_DROP: 'cat1_compact_top_edge_drop',
        EDGE_PEEK_AFTER_DRAG: 'edge_peek_after_drag',
        SOCIAL_PING_DONE: 'social_ping_done',
        SOCIAL_PING_FAILED: 'social_ping_failed',
        SMALL_MOVE_DONE: 'small_move_done',
        SMALL_MOVE_CANCELLED: 'small_move_cancelled',
        EAT_DONE: 'eat_done',
        EAT_CANCELLED: 'eat_cancelled',
        PLAY_DONE: 'play_done',
        PLAY_CANCELLED: 'play_cancelled',
        CAT1_IDLE_RANDOM_DONE: 'cat1_idle_random_done',
        CAT1_IDLE_RANDOM_CANCELLED: 'cat1_idle_random_cancelled',
        CAT2_IDLE_RANDOM_DONE: 'cat2_idle_random_done',
        CAT2_IDLE_RANDOM_CANCELLED: 'cat2_idle_random_cancelled',
        CAT3_IDLE_RANDOM_DONE: 'cat3_idle_random_done',
        CAT3_IDLE_RANDOM_CANCELLED: 'cat3_idle_random_cancelled',
        SLEEP_FEEDBACK_DONE: 'sleep_feedback_done',
        SLEEP_FEEDBACK_FAILED: 'sleep_feedback_failed',
        ACTION_INTERRUPTED_BY_DRAG: 'action_interrupted_by_drag',
        ACTION_INTERRUPTED_BY_RETURN: 'action_interrupted_by_return',
        ACTION_INTERRUPTED_BY_TIER_CHANGE: 'action_interrupted_by_tier_change',
    });

    var MIND_FIELDS: readonly string[] = Object.freeze(['satiety', 'energy', 'interaction_need']);
    var RECENT_EVENT_LIMIT = 40;
    var RECENT_CAT_INTERACTION_LIMIT = 3;
    var SEEN_EVENT_LIMIT = 80;
    var DEBUG_TIMELINE_LIMIT = 600;
    var DEBUG_TIMELINE_DETAIL_FIELDS = Object.freeze([
        'activityId',
        'pathDistancePx',
        'distancePx',
        'movedDistancePx',
        'displacementPx',
        'durationMs',
        'plannedDurationMs',
        'playbackProgress',
        'elapsedMs',
        'inactiveElapsedMs',
        'sinceLastActionMs',
        'type',
        'status',
        'reason',
        'action',
        'actionId',
        'requestId',
        'runId',
        'result',
        'phase',
        'completed',
        'cancelled',
        'entry',
        'targetKind',
        'userInitiated',
        'startedFarFromCat',
        'endedNearCat',
        'startDistanceToCatPx',
        'endDistanceToCatPx',
        'directApproachDistancePx',
        'movementThresholdPx',
    ]);
    var CHAT_MOVED_FAR_DISTANCE_PX = 24;
    var AUTONOMOUS_TICK_INTERVAL_MS = 30 * 1000;
    var CAT1_IDLE_RANDOM_POLICY = Object.freeze({
        tickChance: 0.20,
        cooldownMs: 5 * 60 * 1000,
    });
    var IDLE_RANDOM_POLICY_BY_TIER: Readonly<Record<CatTier, IdlePolicy> & { none?: never }> = Object.freeze({
        cat1: CAT1_IDLE_RANDOM_POLICY,
        cat2: Object.freeze({ tickChance: 0.20, cooldownMs: 60 * 1000 }),
        cat3: Object.freeze({ tickChance: 0.20, cooldownMs: 5 * 60 * 1000 }),
    });
    // 防止连续 hover 在极短时间内反复唤起决策、造成动作连播。
    var HOVER_DEDUPE_WINDOW_MS = 1500;
    var ACTION_START_BURST_GUARD_MS = 60 * 1000;
    var ACTION_REQUEST_LEASE_MS = 5 * 1000;
    var ACTION_ACCEPTED_START_LEASE_MS = 12 * 1000;
    // Needs are points on a 0–100 scale. Intent and curve progress remain 0–1.
    var TIER_NEEDS: Readonly<Record<CatTier, TierNeeds> & { none?: never }> = Object.freeze({
        cat1: Object.freeze({ rest: 0.05, satiety: 0.55, energy: 0.5122, interaction: 2.5156, comfort: 52, halfLifeMinutes: 4 }),
        cat2: Object.freeze({ rest: 0.05, satiety: 0.45, energy: 0.9185, interaction: 0.767, comfort: 44, halfLifeMinutes: 5 }),
        cat3: Object.freeze({ rest: 0.05, satiety: 0.30, energy: 0.5445, interaction: 0.31, comfort: 32, halfLifeMinutes: 6 }),
    });
    // All six scored actions use the same scoring layers and monotonic
    // response curves. Positive need surplus rises quickly enough to answer a
    // dense interaction burst, while the cadence curve keeps ordinary idle
    // restrained and the action cooldown changes only relative candidate order.
    var ACTION_SCORE_POLICY = Object.freeze({
        negativeNeedCurveRange: 14,
        positiveNeedCurveRange: 8,
        positiveNeedCurveCeiling: 78,
        positiveNeedCurveTailCeiling: 20,
        positiveNeedCurveTailScale: 8,
        cadenceFloor: -58,
        dragInterruptionCadenceFloor: -98,
        cadenceCeiling: 18,
        cadenceRecoveryMs: 4.85 * 60 * 1000,
        cooldownRecoveryExponent: 1.9,
    });
    // Short-lived action intent is selector context, independent of needs. A
    // strong, explicit invitation may move the matching action ahead of the
    // ordinary cadence, while its cooldown still lowers its relative priority
    // when another legal action is also eligible.
    var ACTION_INTENT_POLICY = Object.freeze({
        maxContribution: 84,
        cooldownRankRelief: 0.5,
        freshHoldMs: 30 * 1000,
        halfLifeMs: 90 * 1000,
        yarnOfferStrongStrength: 0.9,
        yarnOfferNearStrength: 0.62,
    });
    var INTERACTION_FEEDBACK_POLICY = Object.freeze({
        hover: Object.freeze({ awake: 0.010098, resting: 0.014, awakeCost: 0.1, restingCost: 0.067 }),
        dragStart: Object.freeze({ awake: 0.01, resting: 0.02667 }),
        dragEnd: Object.freeze({ awake: 0.194242, resting: 0.18167 }),
        dragCancelled: Object.freeze({ awake: 0.012, resting: 0.01467 }),
        rapidImmediate: Object.freeze({ awake: 0.08, resting: 0.29333 }),
        rapidTerminal: Object.freeze({ awake: 0.437265, resting: 0.09 }),
        localText: Object.freeze({ awake: 0.109828, resting: 0.10 }),
    });
    var ACCOUNTED_PHYSICAL_ACTIVITY_LIMIT = 48;
    var ACCOUNTED_INTERACTION_ACTIVITY_LIMIT = 48;
    var ACTION_SCORE_CONFIG: Readonly<Partial<Record<string, { threshold: number; cooldownMs: number }>>> = Object.freeze({
        cat1_social_ping: Object.freeze({ threshold: 36, cooldownMs: 8 * 60 * 1000 }),
        cat1_eat_snack: Object.freeze({ threshold: 40, cooldownMs: 8 * 60 * 1000 }),
        cat1_small_move: Object.freeze({ threshold: 51, cooldownMs: 8 * 60 * 1000 }),
        cat1_play_yarn: Object.freeze({ threshold: 52, cooldownMs: 10 * 60 * 1000 }),
        cat2_nap_feedback: Object.freeze({ threshold: 54, cooldownMs: 10 * 60 * 1000 }),
        cat3_sleep_feedback: Object.freeze({ threshold: 50, cooldownMs: 12 * 60 * 1000 }),
    });
    var ACTION_TIE_BREAK: readonly string[] = Object.freeze([
        ACTION_IDS.CAT1_SOCIAL_PING,
        ACTION_IDS.CAT2_NAP_FEEDBACK,
        ACTION_IDS.CAT3_SLEEP_FEEDBACK,
        ACTION_IDS.CAT1_SMALL_MOVE,
        ACTION_IDS.CAT1_EAT_SNACK,
        ACTION_IDS.CAT1_PLAY_YARN,
    ]);
    var autonomousClockGeneration = 0;
    var actionRequestLeaseTimer = 0;
    var actionRequestLeaseGeneration = 0;
    var debugTimeline: Array<ReturnType<typeof createDebugTimelineEntry>> = [];
    var debugTimelineSequence = 0;
    var latestDesktopChatMinimizedSourceAt = 0;
    var latestDesktopChatLifecycleSequence = 0;
    var latestDesktopChatLifecycleTerminal = false;

    var runtimeState = createInitialRuntimeState();

    function hasOwn(object: unknown, key: PropertyKey) {
        return Object.prototype.hasOwnProperty.call(object, key);
    }

    function coerceBoolean<T extends boolean | null>(value: unknown, fallback: T): boolean | T {
        if (value === true || value === false) {
            return value;
        }
        if (typeof value === 'string') {
            var normalized = value.trim().toLowerCase();
            if (normalized === 'true' || normalized === '1' || normalized === 'yes' || normalized === 'on') {
                return true;
            }
            if (normalized === 'false' || normalized === '0' || normalized === 'no' || normalized === 'off') {
                return false;
            }
        }
        return fallback;
    }

    function getDebugQueryOverride() {
        try {
            var search = window.location && typeof window.location.search === 'string'
                ? window.location.search.replace(/^\?/, '')
                : '';
            if (!search) return null;
            var pairs = search.split('&');
            for (var index = 0; index < pairs.length; index += 1) {
                var parts = pairs[index].split('=');
                var key = decodeURIComponent(parts.shift() || '');
                if (key !== DEBUG_QUERY_PARAM) continue;
                var value = decodeURIComponent(parts.join('=').replace(/\+/g, ' '));
                return coerceBoolean(value, null);
            }
        } catch (_) {}
        return null;
    }

    function isDebugEnabled() {
        var queryOverride = getDebugQueryOverride();
        if (queryOverride !== null) {
            return queryOverride;
        }
        if (hasOwn(window, '__NEKO_CAT_MIND_DEBUG__')) {
            return coerceBoolean(window.__NEKO_CAT_MIND_DEBUG__, false);
        }
        try {
            if (window.localStorage) {
                var storedValue = window.localStorage.getItem(DEBUG_SETTING_KEY);
                if (storedValue !== null) {
                    return coerceBoolean(storedValue, false);
                }
            }
        } catch (_) {}
        return false;
    }

    function nowMs() {
        return Date.now();
    }

    function clamp01(value: unknown) {
        var number = Number(value);
        if (!Number.isFinite(number)) {
            return 0;
        }
        return Math.max(0, Math.min(1, number));
    }

    function clonePlain<T>(value: T): T | null {
        if (value === null || value === undefined) {
            return value;
        }
        try {
            return JSON.parse(JSON.stringify(value));
        } catch (_) {
            return null;
        }
    }

    function createInitialMindFields(entry?: Entry): MindFields {
        if (entry === 'auto') return { satiety: 68, energy: 76.26583, interaction_need: 32 };
        return { satiety: 78, energy: 79.33333, interaction_need: 22 };
    }

    function createReturnEpisodeAccumulator(): EpisodeAccumulator {
        return {
            activeChapter: {
                interactionSeen: false,
                activityKinds: [],
            },
            lastRest: null,
        };
    }

    function createInitialRuntimeState(): RuntimeState {
        return {
            active: false,
            entry: null,
            tier: 'none',
            enteredAt: 0,
            updatedAt: 0,
            sequence: 0,
            fields: createInitialMindFields(),
            emotions: createEmotionModel(),
            hiss: createCat1HissTrigger(),
            recentEvents: [],
            recentCatInteractionTimes: [],
            seenEventKeys: [],
            settledPlayKeys: new Set(),
            actionIntentEvidence: {},
            accountedPhysicalActivityIds: [],
            accountedInteractionActivityIds: [],
            interactionGesture: null,
            lastChatMinimizedRect: null,
            lastChatMinimizedState: null,
            lastChatIdleDocked: false,
            lastCompactSurfaceSignature: '',
            lastHoverScheduledAt: 0,
            returnSummaryDraft: null,
            returnEpisodeAccumulator: createReturnEpisodeAccumulator(),
            lastDecision: null,
            scheduler: {
                queued: false,
                pendingTriggers: [],
                deferredTriggers: [],
                providerRecheckNeeded: false,
                lastEvaluatedAt: 0,
                pendingActionRequest: null,
                activeAction: null,
                actionCooldowns: {},
                postActionSettle: null,
                lastIgnoredActionResult: null,
                lastProtocolFailure: null,
            },
            clock: {
                timer: 0,
                generation: 0,
                lastTickAt: 0,
                needsAt: 0,
                restCheckedAt: 0,
                resting: false,
                stopRestWatch: null,
                lastUserInteractionAt: 0,
                lastActionStartedAt: 0,
                // 只记 runner 确认 started 的时间；lastActionStartedAt 在进场时也会被设为锚点。
                lastConfirmedActionStartedAt: 0,
                dragInterruptionRecoveryActive: false,
            },
            lastResetReason: '',
        };
    }

    function normalizeTier(value: unknown): Tier {
        if (value === TIERS.CAT1 || value === TIERS.CAT2 || value === TIERS.CAT3) {
            return value;
        }
        return 'none';
    }

    function isKnownObservationType(type: string) {
        return Object.keys(OBSERVATION_TYPES).some(function (key) {
            return OBSERVATION_TYPES[key as keyof typeof OBSERVATION_TYPES] === type;
        });
    }

    function normalizeRect(rect: Partial<Rect> | undefined | null) {
        if (!rect || typeof rect !== 'object') {
            return null;
        }
        var left = Number(rect.left);
        var top = Number(rect.top);
        var width = Number(rect.width);
        var height = Number(rect.height);
        if (!Number.isFinite(left) || !Number.isFinite(top) ||
            !Number.isFinite(width) || !Number.isFinite(height) ||
            width <= 0 || height <= 0) {
            return null;
        }
        return {
            left: left,
            top: top,
            width: width,
            height: height,
        };
    }

    function rectCenterMoveDistance(previousRect: Partial<Rect> | null, nextRect: Partial<Rect> | null) {
        var previous = normalizeRect(previousRect);
        var next = normalizeRect(nextRect);
        if (!previous || !next) {
            return Infinity;
        }
        var previousX = previous.left + previous.width / 2;
        var previousY = previous.top + previous.height / 2;
        var nextX = next.left + next.width / 2;
        var nextY = next.top + next.height / 2;
        return Math.hypot(nextX - previousX, nextY - previousY);
    }

    function areRectsEqual(previousRect: Partial<Rect> | null, nextRect: Partial<Rect> | null) {
        var previous = normalizeRect(previousRect);
        var next = normalizeRect(nextRect);
        return !!previous && !!next &&
            previous.left === next.left &&
            previous.top === next.top &&
            previous.width === next.width &&
            previous.height === next.height;
    }

    function currentDurationSeconds() {
        if (!runtimeState.enteredAt) {
            return 0;
        }
        return Math.max(0, Math.floor((nowMs() - runtimeState.enteredAt) / 1000));
    }

    function clearAutonomousClock() {
        var clock = runtimeState && runtimeState.clock;
        if (!clock) return;
        if (clock.timer && typeof window.clearInterval === 'function') {
            window.clearInterval(clock.timer);
        }
        clock.timer = 0;
        if (clock.stopRestWatch) clock.stopRestWatch();
        clock.stopRestWatch = null;
    }

    function emitAutonomousTimeObservations(generation: number) {
        if (!runtimeState.active) return;
        var clock = runtimeState.clock;
        if (generation && clock.generation !== generation) return;
        var timestamp = nowMs();
        var elapsedMs = Math.max(0, timestamp - (Number(clock.lastTickAt) || timestamp));
        if (!elapsedMs) return;
        clock.lastTickAt = timestamp;
        var interactionAnchor = Number(clock.lastUserInteractionAt) || runtimeState.enteredAt || timestamp;
        var actionAnchor = Number(clock.lastActionStartedAt) || runtimeState.enteredAt || timestamp;
        var detail = {
            elapsedMs: elapsedMs,
            inactiveElapsedMs: Math.max(0, timestamp - interactionAnchor),
            sinceLastActionMs: Math.max(0, timestamp - actionAnchor),
        };
        observe({
            type: OBSERVATION_TYPES.CAT_ELAPSED,
            source: 'cat-mind-clock',
            tier: runtimeState.tier,
            timestamp: timestamp,
            detail: detail,
        });
        observe({
            type: OBSERVATION_TYPES.INACTIVE_ELAPSED,
            source: 'cat-mind-clock',
            tier: runtimeState.tier,
            timestamp: timestamp,
            detail: detail,
        });
        observe({
            type: OBSERVATION_TYPES.SINCE_LAST_ACTION,
            source: 'cat-mind-clock',
            tier: runtimeState.tier,
            timestamp: timestamp,
            detail: detail,
        });
    }

    function startAutonomousClock(timestamp: number, lastInteractionAt: number) {
        var clock = runtimeState.clock;
        clearAutonomousClock();
        var startedAt = Number.isFinite(Number(timestamp)) ? Number(timestamp) : nowMs();
        clock.lastTickAt = startedAt;
        clock.needsAt = startedAt;
        clock.restCheckedAt = startedAt;
        var providers = window.NekoCatMindActionProviders;
        if (providers && typeof providers.watchRest === 'function') {
            clock.stopRestWatch = providers.watchRest(function () {
                if (clock === runtimeState.clock) syncRest(nowMs(), false);
            });
        }
        clock.resting = isResting();
        var interactionAnchor = Number(lastInteractionAt);
        clock.lastUserInteractionAt = Number.isFinite(interactionAnchor) && interactionAnchor > 0
            ? Math.min(startedAt, interactionAnchor)
            : startedAt;
        clock.lastActionStartedAt = startedAt;
        clock.dragInterruptionRecoveryActive = false;
        clock.generation = ++autonomousClockGeneration;
        if (typeof window.setInterval !== 'function') return;
        var generation = clock.generation;
        clock.timer = window.setInterval(function () {
            emitAutonomousTimeObservations(generation);
        }, AUTONOMOUS_TICK_INTERVAL_MS);
    }

    function clearInteractionFeedback(timestamp: number) {
        runtimeState.hiss.clearInputs();
        dispatchRuntimeEvent(EVENT_NAMES.INTERACTION_RESET, {
            timestamp: timestamp, idleMoodUntil: runtimeState.emotions.idleMoodUntil()
        });
    }

    function resetRuntime(reason?: string) {
        clearAutonomousClock();
        clearActionRequestLeaseTimer();
        runtimeState = createInitialRuntimeState();
        runtimeState.lastResetReason = typeof reason === 'string' ? reason : '';
        clearInteractionFeedback(nowMs());
        emitStateChange('reset');
        return getState();
    }

    function dispatchRuntimeEvent(name: string, detail: unknown) {
        if (!name || typeof window.dispatchEvent !== 'function' || typeof CustomEvent !== 'function') {
            return false;
        }
        try {
            window.dispatchEvent(new CustomEvent(name, { detail: detail }));
            return true;
        } catch (_) {
            return false;
        }
    }

    function getDebugSnapshot() {
        var snapshotAt = nowMs();
        return {
            state: getState(snapshotAt),
            recentEvents: getRecentEvents(),
            returnEpisode: getReturnEpisodeDebugSnapshot(),
            lastDecision: clonePlain(runtimeState.lastDecision),
            scheduler: getSchedulerSnapshot(snapshotAt),
            clock: {
                tickIntervalMs: AUTONOMOUS_TICK_INTERVAL_MS,
                lastTickAt: runtimeState.clock.lastTickAt,
                lastUserInteractionAt: runtimeState.clock.lastUserInteractionAt,
                lastActionStartedAt: runtimeState.clock.lastActionStartedAt,
                lastConfirmedActionStartedAt: runtimeState.clock.lastConfirmedActionStartedAt,
                dragInterruptionRecoveryActive: runtimeState.clock.dragInterruptionRecoveryActive,
            },
            actionIntentEvidence: getActionIntentSnapshot(snapshotAt),
            actionScores: getActionScoreSnapshot(snapshotAt, { prune: false }),
            debugEnabled: isDebugEnabled(),
        };
    }

    function getActiveActionCooldownSnapshot(timestamp: number): MindSnapshot['actionCooldowns'] {
        var result: MindSnapshot['actionCooldowns'] = {};
        Object.keys(runtimeState.scheduler.actionCooldowns).forEach(function (actionId) {
            var cooldown = getActionCooldown(actionId, timestamp, { prune: false });
            if (cooldown.active) {
                result[actionId] = clonePlain(runtimeState.scheduler.actionCooldowns[actionId]);
            }
        });
        return result;
    }

    function getSchedulerSnapshot(timestamp: number): SchedulerSnapshot {
        var snapshot: SchedulerSnapshot = clonePlain(runtimeState.scheduler) || {};
        snapshot.actionCooldowns = getActiveActionCooldownSnapshot(timestamp);
        return snapshot;
    }

    function normalizeDebugTimelineDetail(detail: unknown) {
        var source = detail && typeof detail === 'object' ? detail : {};
        var normalized: Record<string, JsonValue> = {};
        DEBUG_TIMELINE_DETAIL_FIELDS.forEach(function (field) {
            if (!hasOwn(source, field)) return;
            var value = sanitizeValue((source as Record<string, unknown>)[field], 0);
            if (value !== undefined) normalized[field] = value;
        });
        return normalized;
    }

    function normalizeDebugTimelineObservation(observation?: Observation) {
        if (!observation || typeof observation !== 'object') return null;
        return {
            type: typeof observation.type === 'string' ? observation.type : '',
            source: typeof observation.source === 'string' ? observation.source : '',
            tier: normalizeTier(observation.tier),
            timestamp: Number.isFinite(Number(observation.timestamp)) ? Number(observation.timestamp) : 0,
            detail: normalizeDebugTimelineDetail(observation.detail),
        };
    }

    function normalizeDebugTimelineAction(action?: ActionTrace | null) {
        if (!action || typeof action !== 'object') return null;
        return {
            requestId: typeof action.requestId === 'string' ? action.requestId : '',
            actionId: typeof action.actionId === 'string' ? action.actionId : '',
            runId: typeof action.runId === 'string' ? action.runId : '',
            source: typeof action.source === 'string' ? action.source : '',
            tier: normalizeTier(action.tier),
            timestamp: Number.isFinite(Number(action.timestamp)) ? Number(action.timestamp) : 0,
            acceptedAt: Number.isFinite(Number(action.acceptedAt)) ? Number(action.acceptedAt) : 0,
            startedAt: Number.isFinite(Number(action.startedAt)) ? Number(action.startedAt) : 0,
        };
    }

    function normalizeDebugTimelineScheduler(snapshot: DebugSnapshot) {
        var scheduler: SchedulerSnapshot = snapshot && snapshot.scheduler && typeof snapshot.scheduler === 'object'
            ? snapshot.scheduler
            : {};
        return {
            queued: scheduler.queued === true,
            pendingTriggers: Array.isArray(scheduler.pendingTriggers) ? scheduler.pendingTriggers.slice(0, 20) : [],
            deferredTriggers: Array.isArray(scheduler.deferredTriggers) ? scheduler.deferredTriggers.slice(0, 20) : [],
            providerRecheckNeeded: scheduler.providerRecheckNeeded === true,
            lastEvaluatedAt: Number.isFinite(Number(scheduler.lastEvaluatedAt))
                ? Number(scheduler.lastEvaluatedAt)
                : 0,
            pendingActionRequest: normalizeDebugTimelineAction(scheduler.pendingActionRequest),
            activeAction: normalizeDebugTimelineAction(scheduler.activeAction),
            postActionSettle: normalizeDebugTimelineAction(scheduler.postActionSettle),
            lastIgnoredActionResult: normalizeDebugTimelineDetail(scheduler.lastIgnoredActionResult),
            lastProtocolFailure: normalizeDebugTimelineDetail(scheduler.lastProtocolFailure),
        };
    }

    function normalizeDebugTimelineNumber(value: unknown) {
        if (value === null || value === undefined || value === '') return null;
        var number = Number(value);
        return Number.isFinite(number) ? number : null;
    }

    function normalizeDebugTimelineDecision(decision: Decision | null) {
        if (!decision || typeof decision !== 'object') return null;
        var candidates = Array.isArray(decision.candidates) ? decision.candidates : [];
        return {
            trigger: typeof decision.trigger === 'string' ? decision.trigger : '',
            triggerTypes: Array.isArray(decision.triggerTypes) ? decision.triggerTypes.slice(0, 20) : [],
            outcome: typeof decision.outcome === 'string' ? decision.outcome : '',
            reason: typeof decision.reason === 'string' ? decision.reason : '',
            timestamp: Number.isFinite(Number(decision.timestamp)) ? Number(decision.timestamp) : 0,
            request: normalizeDebugTimelineAction(decision.request),
            execution: normalizeActionExecutionForDebug(decision.execution),
            candidates: candidates.slice(0, 12).map(function (candidate) {
                var item: DebugCandidate = candidate && typeof candidate === 'object' ? candidate : {};
                var providerDetail = item.providerDetail && typeof item.providerDetail === 'object'
                    ? item.providerDetail
                    : {};
                return {
                    actionId: typeof item.actionId === 'string' ? item.actionId : '',
                    score: normalizeDebugTimelineNumber(item.score),
                    threshold: normalizeDebugTimelineNumber(item.threshold),
                    needSurplus: normalizeDebugTimelineNumber(item.needSurplus),
                    needContribution: normalizeDebugTimelineNumber(item.needContribution),
                    cadenceAdjustment: normalizeDebugTimelineNumber(item.cadenceAdjustment),
                    eligibilityScore: normalizeDebugTimelineNumber(item.eligibilityScore),
                    cooldownSortRank: normalizeDebugTimelineNumber(item.cooldownSortRank),
                    allowed: item.allowed === true,
                    reason: typeof item.reason === 'string' ? item.reason : '',
                    providerReason: typeof providerDetail.failedCheck === 'string'
                        ? providerDetail.failedCheck
                        : '',
                };
            }),
        };
    }

    function createDebugTimelineEntry(reason: string, timestamp: number, detail: DebugDetail, snapshot: DebugSnapshot) {
        var state: Partial<MindSnapshot> = snapshot && snapshot.state && typeof snapshot.state === 'object' ? snapshot.state : {};
        var clock: Partial<Clock> = snapshot && snapshot.clock && typeof snapshot.clock === 'object' ? snapshot.clock : {};
        var observation = detail && detail.observation;
        return Object.freeze({
            sequence: ++debugTimelineSequence,
            timestamp: timestamp,
            reason: typeof reason === 'string' ? reason : 'state-update',
            observation: normalizeDebugTimelineObservation(observation),
            detail: normalizeDebugTimelineDetail(detail),
            active: state.active === true,
            tier: normalizeTier(state.tier),
            fields: clonePlain(state.fields) || {},
            emotions: clonePlain(state.emotions),
            appearance: state.appearance,
            interactionGesture: runtimeState.interactionGesture ? {
                startedAt: Number(runtimeState.interactionGesture.startedAt) || 0,
                rapidApplied: runtimeState.interactionGesture.rapidApplied === true,
            } : null,
            clock: {
                lastTickAt: Number(clock.lastTickAt) || 0,
                lastUserInteractionAt: Number(clock.lastUserInteractionAt) || 0,
                lastActionStartedAt: Number(clock.lastActionStartedAt) || 0,
                lastConfirmedActionStartedAt: Number(clock.lastConfirmedActionStartedAt) || 0,
                dragInterruptionRecoveryActive: clock.dragInterruptionRecoveryActive === true,
            },
            scheduler: normalizeDebugTimelineScheduler(snapshot),
            decision: normalizeDebugTimelineDecision(snapshot && snapshot.lastDecision),
        });
    }

    function appendDebugTimeline(reason: string, timestamp: number, detail: DebugDetail, snapshot: DebugSnapshot) {
        var entry = createDebugTimelineEntry(reason, timestamp, detail, snapshot);
        debugTimeline.push(entry);
        if (debugTimeline.length > DEBUG_TIMELINE_LIMIT) {
            debugTimeline.splice(0, debugTimeline.length - DEBUG_TIMELINE_LIMIT);
        }
        // Debug mode is explicitly opt-in. Keep the trace both in memory for a
        // deterministic export and in DevTools for cases where the page exits.
        // Entries contain only allowlisted runtime facts, never chat text.
        try {
            if (typeof console !== 'undefined' && console && typeof console.log === 'function') {
                console.log('[CatMindTrace] ' + JSON.stringify(entry));
            }
        } catch (_) {}
        return entry;
    }

    function getDebugTimeline() {
        return clonePlain(debugTimeline) || [];
    }

    function clearDebugTimeline() {
        debugTimeline = [];
        debugTimelineSequence = 0;
        return true;
    }

    function exportDebugTimeline() {
        return JSON.stringify({
            schemaVersion: 1,
            exportedAt: nowMs(),
            entryCount: debugTimeline.length,
            entries: getDebugTimeline(),
        }, null, 2);
    }

    function emitStateChange(reason: string, detail?: DebugDetail | null) {
        // State-change carries a complete debug snapshot and is only consumed by
        // the opt-in inspector. Keep Cat Mind's runtime independent from it.
        if (!isDebugEnabled()) return false;
        var normalizedReason = typeof reason === 'string' ? reason : 'state-update';
        var timestamp = nowMs();
        var eventDetail = clonePlain(detail) || {};
        var snapshot = getDebugSnapshot();
        appendDebugTimeline(normalizedReason, timestamp, eventDetail, snapshot);
        return dispatchRuntimeEvent(EVENT_NAMES.STATE_CHANGE, {
            reason: normalizedReason,
            timestamp: timestamp,
            detail: eventDetail,
            snapshot: snapshot,
        });
    }

    function normalizeDebugDecision(decision: Decision | null): Decision | null {
        if (!decision || typeof decision !== 'object') {
            return null;
        }
        var candidates = Array.isArray(decision.candidates) ? decision.candidates : [];
        return {
            trigger: typeof decision.trigger === 'string' ? decision.trigger : '',
            triggerTypes: Array.isArray(decision.triggerTypes)
                ? decision.triggerTypes.slice(0, 12).filter(function (type) { return typeof type === 'string'; })
                : [],
            outcome: typeof decision.outcome === 'string' ? decision.outcome : '',
            reason: typeof decision.reason === 'string' ? decision.reason : '',
            timestamp: Number.isFinite(Number(decision.timestamp)) ? Number(decision.timestamp) : nowMs(),
            candidates: candidates.slice(0, 12).map(function (candidate) {
                var item: DebugCandidate = candidate && typeof candidate === 'object' ? candidate : {};
                var score = item.score === null || item.score === undefined ? null : Number(item.score);
                var baseScore = item.baseScore === null || item.baseScore === undefined ? null : Number(item.baseScore);
                var threshold = item.threshold === null || item.threshold === undefined ? null : Number(item.threshold);
                var needSurplus = item.needSurplus === null || item.needSurplus === undefined
                    ? null
                    : Number(item.needSurplus);
                var needContribution = item.needContribution === null || item.needContribution === undefined
                    ? null
                    : Number(item.needContribution);
                var cadenceAdjustment = item.cadenceAdjustment === null || item.cadenceAdjustment === undefined
                    ? null
                    : Number(item.cadenceAdjustment);
                var intentLevel = item.intentLevel === null || item.intentLevel === undefined
                    ? null
                    : Number(item.intentLevel);
                var intentContribution = item.intentContribution === null || item.intentContribution === undefined
                    ? null
                    : Number(item.intentContribution);
                var intentCurveFactor = item.intentCurveFactor === null || item.intentCurveFactor === undefined
                    ? null
                    : Number(item.intentCurveFactor);
                var eligibilityScore = item.eligibilityScore === null || item.eligibilityScore === undefined
                    ? null
                    : Number(item.eligibilityScore);
                var cooldownSortRank = item.cooldownSortRank === null || item.cooldownSortRank === undefined
                    ? null
                    : Number(item.cooldownSortRank);
                var cooldownRemainingMs = item.cooldownRemainingMs === null || item.cooldownRemainingMs === undefined
                    ? null
                    : Number(item.cooldownRemainingMs);
                var cooldownRecoveryFactor = item.cooldownRecoveryFactor === null || item.cooldownRecoveryFactor === undefined
                    ? null
                    : Number(item.cooldownRecoveryFactor);
                var cadenceCurveProgress = item.cadenceCurveProgress === null || item.cadenceCurveProgress === undefined
                    ? null
                    : Number(item.cadenceCurveProgress);
                var cadenceCurveFactor = item.cadenceCurveFactor === null || item.cadenceCurveFactor === undefined
                    ? null
                    : Number(item.cadenceCurveFactor);
                var cooldownCurveFactor = item.cooldownCurveFactor === null || item.cooldownCurveFactor === undefined
                    ? null
                    : Number(item.cooldownCurveFactor);
                return {
                    actionId: typeof item.actionId === 'string' ? item.actionId : '',
                    score: Number.isFinite(score) ? score : null,
                    baseScore: Number.isFinite(baseScore) ? baseScore : null,
                    threshold: Number.isFinite(threshold) ? threshold : null,
                    needSurplus: Number.isFinite(needSurplus) ? needSurplus : null,
                    needContribution: Number.isFinite(needContribution) ? needContribution : null,
                    cadenceAdjustment: Number.isFinite(cadenceAdjustment) ? cadenceAdjustment : null,
                    cadenceCurveProgress: Number.isFinite(cadenceCurveProgress) ? cadenceCurveProgress : null,
                    cadenceCurveFactor: Number.isFinite(cadenceCurveFactor) ? cadenceCurveFactor : null,
                    intentLevel: Number.isFinite(intentLevel) ? intentLevel : null,
                    intentContribution: Number.isFinite(intentContribution) ? intentContribution : null,
                    intentCurveFactor: Number.isFinite(intentCurveFactor) ? intentCurveFactor : null,
                    intentReason: typeof item.intentReason === 'string' ? item.intentReason : '',
                    eligibilityScore: Number.isFinite(eligibilityScore) ? eligibilityScore : null,
                    cooldownApplied: item.cooldownApplied === true,
                    cooldownSortRank: Number.isFinite(cooldownSortRank) ? cooldownSortRank : null,
                    cooldownRemainingMs: Number.isFinite(cooldownRemainingMs) ? cooldownRemainingMs : null,
                    cooldownRecoveryFactor: Number.isFinite(cooldownRecoveryFactor) ? cooldownRecoveryFactor : null,
                    cooldownCurveFactor: Number.isFinite(cooldownCurveFactor) ? cooldownCurveFactor : null,
                    allowed: item.allowed === true,
                    reason: typeof item.reason === 'string' ? item.reason : '',
                    providerDetail: sanitizeDetail(item.providerDetail),
                };
            }),
            request: normalizeActionRequestForDebug(decision.request),
            execution: normalizeActionExecutionForDebug(decision.execution),
        };
    }

    function normalizeActionRequestForDebug(request: ActionTrace | null | undefined) {
        if (!request || typeof request !== 'object') return null;
        return {
            requestId: typeof request.requestId === 'string' ? request.requestId : '',
            actionId: typeof request.actionId === 'string' ? request.actionId : '',
            source: typeof request.source === 'string' ? request.source : '',
            tier: normalizeTier(request.tier),
            timestamp: Number.isFinite(Number(request.timestamp)) ? Number(request.timestamp) : 0,
            runId: typeof request.runId === 'string' ? request.runId : '',
        };
    }

    function normalizeActionExecutionForDebug(execution: ActionTrace | null | undefined) {
        if (!execution || typeof execution !== 'object') return null;
        return {
            state: typeof execution.state === 'string' ? execution.state : '',
            reason: typeof execution.reason === 'string' ? execution.reason : '',
            requestId: typeof execution.requestId === 'string' ? execution.requestId : '',
            actionId: typeof execution.actionId === 'string' ? execution.actionId : '',
            runId: typeof execution.runId === 'string' ? execution.runId : '',
            timestamp: Number.isFinite(Number(execution.timestamp)) ? Number(execution.timestamp) : 0,
        };
    }

    function recordDecision(decision: Decision | null) {
        runtimeState.lastDecision = normalizeDebugDecision(decision);
        emitStateChange('decision', { decision: runtimeState.lastDecision });
        return clonePlain(runtimeState.lastDecision);
    }

    function updateDecisionExecution(execution: ActionTrace | null | undefined) {
        if (!runtimeState.lastDecision) return;
        runtimeState.lastDecision.execution = normalizeActionExecutionForDebug(execution);
    }

    function createActionRequest(actionId: string, candidate: Candidate, triggerTypes: string[], timestamp: number): ActionRequest {
        var requestId = [
            'cat-mind',
            actionId,
            runtimeState.sequence + 1,
            timestamp,
        ].join(':');
        return Object.freeze({
            requestId: requestId,
            actionId: actionId,
            source: 'cat_mind',
            tier: runtimeState.tier,
            timestamp: timestamp,
            detail: Object.freeze({
                triggerTypes: Array.isArray(triggerTypes) ? triggerTypes.slice(0, 12) : [],
                score: candidate && Number.isFinite(Number(candidate.score)) ? Number(candidate.score) : null,
            }),
        });
    }

    function clearActionRequestLeaseTimer() {
        actionRequestLeaseGeneration += 1;
        if (!actionRequestLeaseTimer) return;
        if (typeof window.clearTimeout === 'function') {
            window.clearTimeout(actionRequestLeaseTimer);
        }
        actionRequestLeaseTimer = 0;
    }

    function getActionRequestLeaseDeadline(pending: ActionRequest | null) {
        if (!pending || typeof pending !== 'object') return null;
        var acceptedAt = Number(pending.acceptedAt);
        var requestedAt = Number(pending.timestamp);
        var accepted = Number.isFinite(acceptedAt) && acceptedAt > 0;
        var anchor = accepted ? acceptedAt : requestedAt;
        if (!Number.isFinite(anchor)) return null;
        return anchor + (accepted ? ACTION_ACCEPTED_START_LEASE_MS : ACTION_REQUEST_LEASE_MS);
    }

    function armActionRequestLeaseTimer(pending: ActionRequest | null) {
        clearActionRequestLeaseTimer();
        if (!runtimeState.active || !pending ||
            typeof window.setTimeout !== 'function' ||
            typeof window.clearTimeout !== 'function') {
            return false;
        }
        var deadline = getActionRequestLeaseDeadline(pending);
        if (!Number.isFinite(deadline)) return false;
        var requestId = pending.requestId;
        var runId = pending.runId || '';
        var generation = actionRequestLeaseGeneration;
        actionRequestLeaseTimer = window.setTimeout(function () {
            if (generation !== actionRequestLeaseGeneration) return;
            actionRequestLeaseTimer = 0;
            var current = runtimeState.scheduler.pendingActionRequest;
            if (!runtimeState.active || !current ||
                current.requestId !== requestId ||
                (current.runId || '') !== runId) {
                return;
            }
            var timestamp = nowMs();
            if (timestamp < deadline!) return;
            if (expireStaleActionRequest(timestamp)) {
                // Only retained input/provider triggers are reconsidered here.
                // An expired request must not become a self-retrying 5s loop.
                queueDeferredDecisionIfNeeded();
            }
        }, Math.max(0, deadline! - nowMs()));
        return true;
    }

    function acknowledgeActionRequest(detail: Report) {
        var response = detail && typeof detail === 'object' ? detail : {};
        var pending = runtimeState.scheduler.pendingActionRequest;
        if (!pending ||
            response.requestId !== pending.requestId ||
            response.actionId !== pending.actionId) {
            return false;
        }
        var status = typeof response.status === 'string' ? response.status : '';
        var timestamp = Number(response.timestamp);
        if (!Number.isFinite(timestamp)) timestamp = nowMs();
        var reason = typeof response.reason === 'string' && response.reason
            ? response.reason
            : status;
        var runId = typeof response.runId === 'string' ? response.runId : '';
        if (status === 'accepted') {
            if (!runId || (pending.runId && pending.runId !== runId)) return false;
            if (pending.runId === runId) return true;
            runtimeState.scheduler.pendingActionRequest = Object.assign({}, pending, {
                runId: runId,
                acceptedAt: timestamp,
            });
            armActionRequestLeaseTimer(runtimeState.scheduler.pendingActionRequest);
            updateDecisionExecution({
                state: 'accepted',
                reason: reason || 'runner_accepted',
                requestId: pending.requestId,
                actionId: pending.actionId,
                runId: runId,
                timestamp: timestamp,
            });
            emitStateChange('action-request-accepted', { actionId: pending.actionId, requestId: pending.requestId });
            return true;
        }
        if (status === 'started') {
            if (!runId || pending.runId !== runId) return false;
            clearActionRequestLeaseTimer();
            runtimeState.scheduler.pendingActionRequest = null;
            runtimeState.scheduler.activeAction = {
                requestId: pending.requestId,
                actionId: pending.actionId,
                source: pending.source,
                tier: pending.tier,
                startedAt: timestamp,
                runId: runId,
            };
            runtimeState.scheduler.actionCooldowns[pending.actionId] = {
                startedAt: timestamp,
                requestId: pending.requestId,
                fullCooldownMs: getActionCooldownDurationMs(pending.actionId),
            };
            runtimeState.clock.lastActionStartedAt = timestamp;
            runtimeState.clock.lastConfirmedActionStartedAt = timestamp;
            runtimeState.clock.dragInterruptionRecoveryActive = false;
            // Intent is consumed only after the existing runner proves it
            // really started. accepted/rejected/provider dry-run never spend it.
            clearActionIntentEvidence(pending.actionId);
            if (!hasFreshActionIntent(timestamp)) {
                runtimeState.scheduler.providerRecheckNeeded = false;
            }
            updateDecisionExecution({
                state: 'started',
                reason: reason || 'runner_started',
                requestId: pending.requestId,
                actionId: pending.actionId,
                runId: runId,
                timestamp: timestamp,
            });
            emitStateChange('action-started', { actionId: pending.actionId, requestId: pending.requestId });
            return true;
        }
        if (status === 'rejected') {
            if (pending.runId) return false;
            clearActionRequestLeaseTimer();
            runtimeState.scheduler.pendingActionRequest = null;
            updateDecisionExecution({
                state: 'rejected',
                reason: reason || 'adapter_rejected',
                requestId: pending.requestId,
                actionId: pending.actionId,
                timestamp: timestamp,
            });
            emitStateChange('action-request-rejected', { actionId: pending.actionId, requestId: pending.requestId });
            return true;
        }
        return false;
    }

    function settleActionLifecycleFromResult(detail: Report) {
        var result = detail && typeof detail === 'object' ? detail : {};
        var actionId = typeof result.actionId === 'string' ? result.actionId : '';
        var requestId = result.detail && typeof result.detail.requestId === 'string'
            ? result.detail.requestId
            : '';
        var runId = result.detail && typeof result.detail.runId === 'string'
            ? result.detail.runId
            : '';
        var isCatMindRun = result.source === 'cat_mind';
        var isTerminal = result.result === 'done' ||
            result.result === 'failed' ||
            result.result === 'cancelled' ||
            result.result === 'interrupted';
        // Legacy presentation may still emit its own completion signals. Cat Mind
        // only settles a lifecycle it started itself; anything else is debug-only.
        if (!isCatMindRun) return { settled: false, applyResult: false };
        if (!isTerminal) return { settled: false, applyResult: false };
        var timestamp = Number(result.timestamp);
        if (!Number.isFinite(timestamp)) timestamp = nowMs();
        var scheduler = runtimeState.scheduler;
        var pending = scheduler.pendingActionRequest;
        var active = scheduler.activeAction;
        if (pending &&
            pending.actionId === actionId &&
            pending.requestId === requestId &&
            pending.runId &&
            pending.runId === runId) {
            clearActionRequestLeaseTimer();
            scheduler.pendingActionRequest = null;
            scheduler.lastProtocolFailure = {
                type: 'result_before_started',
                requestId: pending.requestId,
                actionId: pending.actionId,
                runId: pending.runId,
                result: result.result,
                timestamp: timestamp,
            };
            updateDecisionExecution({
                state: 'result_before_started',
                reason: typeof result.reason === 'string' ? result.reason : 'runner_result',
                requestId: pending.requestId,
                actionId: pending.actionId,
                runId: pending.runId,
                timestamp: timestamp,
            });
            emitStateChange('action-protocol-failure', clonePlain(scheduler.lastProtocolFailure));
            return { settled: true, applyResult: false };
        }
        if (active &&
            active.actionId === actionId &&
            active.requestId === requestId &&
            active.runId === runId) {
            runtimeState.clock.dragInterruptionRecoveryActive = result.result === 'interrupted' &&
                actionInterruptionObservationType(result.reason) === OBSERVATION_TYPES.ACTION_INTERRUPTED_BY_DRAG;
            scheduler.activeAction = null;
            scheduler.postActionSettle = {
                requestId: active.requestId,
                actionId: active.actionId,
                runId: active.runId,
            };
            updateDecisionExecution({
                state: 'result',
                reason: typeof result.reason === 'string' ? result.reason : 'runner_result',
                requestId: active.requestId,
                actionId: active.actionId,
                runId: active.runId,
                timestamp: timestamp,
            });
            return { settled: true, applyResult: true };
        }
        return { settled: false, applyResult: false };
    }

    function getActionScoreConfig(actionId: string) {
        return ACTION_SCORE_CONFIG[actionId] || null;
    }

    function getActionCooldownDurationMs(actionId: string) {
        var scoreConfig = getActionScoreConfig(actionId);
        if (scoreConfig) return Number(scoreConfig.cooldownMs) || 0;
        if (actionId === ACTION_IDS.CAT1_IDLE_RANDOM) return IDLE_RANDOM_POLICY_BY_TIER.cat1.cooldownMs;
        if (actionId === ACTION_IDS.CAT2_IDLE_RANDOM) return IDLE_RANDOM_POLICY_BY_TIER.cat2.cooldownMs;
        if (actionId === ACTION_IDS.CAT3_IDLE_RANDOM) return IDLE_RANDOM_POLICY_BY_TIER.cat3.cooldownMs;
        return 0;
    }

    function getActionTieBreakIndex(actionId: string) {
        var index = ACTION_TIE_BREAK.indexOf(actionId);
        return index === -1 ? ACTION_TIE_BREAK.length : index;
    }

    function smoothstep01(value: unknown) {
        var normalized = Math.max(0, Math.min(1, Number(value) || 0));
        return normalized * normalized * (3 - 2 * normalized);
    }

    function getDecayedActionIntentLevel(record: Intent | undefined, timestamp: number) {
        if (!record || typeof record !== 'object') return 0;
        var level = clamp01(record.level);
        var updatedAt = Number(record.updatedAt);
        if (!level || !Number.isFinite(updatedAt)) return 0;
        var ageMs = Math.max(0, (Number(timestamp) || nowMs()) - updatedAt);
        if (ageMs <= ACTION_INTENT_POLICY.freshHoldMs) return level;
        var decayMs = ageMs - ACTION_INTENT_POLICY.freshHoldMs;
        return level * Math.pow(0.5, decayMs / ACTION_INTENT_POLICY.halfLifeMs);
    }

    function addActionIntentEvidence(actionId: string, strength: number, timestamp: number, reason: string) {
        if (!getActionScoreConfig(actionId)) return 0;
        var evidenceAt = Number.isFinite(Number(timestamp)) ? Number(timestamp) : nowMs();
        var current = getDecayedActionIntentLevel(runtimeState.actionIntentEvidence[actionId], evidenceAt);
        var normalizedStrength = clamp01(strength);
        if (!normalizedStrength) return current;
        var next = current + normalizedStrength * (1 - current);
        runtimeState.actionIntentEvidence[actionId] = {
            level: next,
            updatedAt: evidenceAt,
            reason: typeof reason === 'string' ? reason : '',
        };
        return next;
    }

    function clearActionIntentEvidence(actionId: string) {
        if (!runtimeState.actionIntentEvidence || typeof runtimeState.actionIntentEvidence !== 'object') {
            runtimeState.actionIntentEvidence = {};
            return;
        }
        delete runtimeState.actionIntentEvidence[actionId];
    }

    function getActionIntentContribution(actionId: string, timestamp: number) {
        var record = runtimeState.actionIntentEvidence && runtimeState.actionIntentEvidence[actionId];
        var level = getDecayedActionIntentLevel(record, timestamp);
        if (level < 0.0001) level = 0;
        var curveFactor = smoothstep01(level);
        return {
            level: level,
            contribution: ACTION_INTENT_POLICY.maxContribution * curveFactor,
            curveFactor: curveFactor,
            updatedAt: record && Number.isFinite(Number(record.updatedAt)) ? Number(record.updatedAt) : 0,
            reason: record && typeof record.reason === 'string' ? record.reason : '',
        };
    }

    function getActionIntentSnapshot(timestamp: number) {
        var snapshot: Record<string, Intent & { contribution: number }> = {};
        [
            ACTION_IDS.CAT1_SOCIAL_PING,
            ACTION_IDS.CAT1_EAT_SNACK,
            ACTION_IDS.CAT1_SMALL_MOVE,
            ACTION_IDS.CAT1_PLAY_YARN,
            ACTION_IDS.CAT2_NAP_FEEDBACK,
            ACTION_IDS.CAT3_SLEEP_FEEDBACK,
        ].forEach(function (actionId) {
            var intent = getActionIntentContribution(actionId, timestamp);
            if (!intent.level) return;
            snapshot[actionId] = {
                level: Math.round(intent.level * 10000) / 10000,
                contribution: Math.round(intent.contribution * 100) / 100,
                updatedAt: intent.updatedAt,
                reason: intent.reason,
            };
        });
        return snapshot;
    }

    function getYarnOfferIntentStrength(observation: Observation) {
        var detail = observation && observation.detail && typeof observation.detail === 'object'
            ? observation.detail
            : {};
        if (detail.interruptedYarn === true || detail.userInitiated !== true || detail.endedNearCat !== true) return 0;
        var startDistance = Number(detail.startDistanceToCatPx);
        var endDistance = Number(detail.endDistanceToCatPx);
        var directApproachDistance = Number(detail.directApproachDistancePx);
        if (!Number.isFinite(directApproachDistance) &&
            Number.isFinite(startDistance) && Number.isFinite(endDistance)) {
            directApproachDistance = startDistance - endDistance;
        }
        var pathDistance = Number(detail.pathDistancePx);
        var movementThreshold = Math.max(1, Number(detail.movementThresholdPx) || CHAT_MOVED_FAR_DISTANCE_PX);
        if (detail.startedFarFromCat === true &&
            Number.isFinite(directApproachDistance) && directApproachDistance >= movementThreshold) {
            return ACTION_INTENT_POLICY.yarnOfferStrongStrength;
        }
        // A meaningful near-to-near offer is weaker on its own, but repeated
        // offers saturate naturally through the same evidence merge curve.
        if ((Number.isFinite(directApproachDistance) && directApproachDistance >= movementThreshold) ||
            (Number.isFinite(pathDistance) && pathDistance >= movementThreshold)) {
            return ACTION_INTENT_POLICY.yarnOfferNearStrength;
        }
        return 0;
    }

    function applyActionIntentObservation(observation: Observation) {
        if (!observation || !observation.type) return;
        if (observation.type === OBSERVATION_TYPES.CAT1_LOCAL_PLAY_DONE) {
            // The existing 25% journey-local runner can genuinely fulfil the
            // same explicit invitation. Consume only the evidence: this local
            // tail still writes no Cat Mind cooldown or return-episode action.
            clearActionIntentEvidence(ACTION_IDS.CAT1_PLAY_YARN);
            runtimeState.scheduler.providerRecheckNeeded = false;
            return;
        }
        if (observation.type !== OBSERVATION_TYPES.CHAT_YARN_DRAG_COMPLETED) return;
        var strength = getYarnOfferIntentStrength(observation);
        if (strength) {
            recordCatInteraction(observation.timestamp);
            addActionIntentEvidence(
                ACTION_IDS.CAT1_PLAY_YARN,
                strength,
                observation.timestamp,
                strength === ACTION_INTENT_POLICY.yarnOfferStrongStrength
                    ? 'yarn_offer_far_to_near'
                    : 'yarn_offer_near'
            );
            return;
        }
        var detail = observation.detail || {};
        var startDistance = Number(detail.startDistanceToCatPx);
        var endDistance = Number(detail.endDistanceToCatPx);
        var movementThreshold = Math.max(1, Number(detail.movementThresholdPx) || CHAT_MOVED_FAR_DISTANCE_PX);
        if (detail.userInitiated === true && Number.isFinite(startDistance) && Number.isFinite(endDistance) &&
            endDistance - startDistance >= movementThreshold) {
            clearActionIntentEvidence(ACTION_IDS.CAT1_PLAY_YARN);
        }
    }

    function getNeedContribution(needSurplus: number) {
        var negativeRange = ACTION_SCORE_POLICY.negativeNeedCurveRange;
        if (needSurplus < 0) {
            if (needSurplus <= -negativeRange) return needSurplus;
            return -negativeRange * smoothstep01(Math.abs(needSurplus) / negativeRange);
        }
        var positiveRange = ACTION_SCORE_POLICY.positiveNeedCurveRange;
        if (needSurplus <= positiveRange) {
            return ACTION_SCORE_POLICY.positiveNeedCurveCeiling * smoothstep01(
                needSurplus / positiveRange
            );
        }
        // Preserve the responsive 0..+8 curve, then keep a shallow asymptotic
        // tail instead of flattening every highly-needed action to the same
        // score. This restores state-driven ordering during dense interaction.
        var tailSurplus = needSurplus - positiveRange;
        return ACTION_SCORE_POLICY.positiveNeedCurveCeiling +
            ACTION_SCORE_POLICY.positiveNeedCurveTailCeiling *
            (1 - Math.exp(-tailSurplus / ACTION_SCORE_POLICY.positiveNeedCurveTailScale));
    }

    function getActionCooldown(actionId: string, timestamp: number, options?: CooldownOptions) {
        var shouldPrune = !(options && options.prune === false);
        var cooldown = runtimeState.scheduler.actionCooldowns[actionId];
        var configuredCooldownMs = getActionCooldownDurationMs(actionId);
        if (!configuredCooldownMs || !cooldown) {
            return { active: false, remainingMs: 0, recoveryFactor: 0, curveFactor: 0 };
        }
        var startedAt = Number(cooldown.startedAt);
        var fullCooldownMs = Number(cooldown.fullCooldownMs) || configuredCooldownMs;
        if (!Number.isFinite(startedAt) || !Number.isFinite(fullCooldownMs) || fullCooldownMs <= 0) {
            if (shouldPrune) delete runtimeState.scheduler.actionCooldowns[actionId];
            return { active: false, remainingMs: 0, recoveryFactor: 0, curveFactor: 0 };
        }
        var elapsedMs = Math.max(0, (Number(timestamp) || nowMs()) - startedAt);
        var remainingMs = Math.max(0, fullCooldownMs - elapsedMs);
        if (!remainingMs) {
            if (shouldPrune) delete runtimeState.scheduler.actionCooldowns[actionId];
            return { active: false, remainingMs: 0, recoveryFactor: 0, curveFactor: 0 };
        }
        var recoveryFactor = Math.min(1, remainingMs / fullCooldownMs);
        var elapsedProgress = 1 - recoveryFactor;
        var curveFactor = 1 - Math.pow(elapsedProgress, ACTION_SCORE_POLICY.cooldownRecoveryExponent);
        return {
            active: true,
            remainingMs: remainingMs,
            recoveryFactor: recoveryFactor,
            curveFactor: curveFactor,
        };
    }

    function pruneExpiredActionCooldowns(timestamp: number) {
        Object.keys(runtimeState.scheduler.actionCooldowns).forEach(function (actionId) {
            getActionCooldown(actionId, timestamp);
        });
    }

    function isActionTierAllowed(actionId: string, tier: Tier) {
        if (tier === TIERS.CAT1) {
            return actionId === ACTION_IDS.CAT1_SOCIAL_PING ||
                actionId === ACTION_IDS.CAT1_EAT_SNACK ||
                actionId === ACTION_IDS.CAT1_SMALL_MOVE ||
                actionId === ACTION_IDS.CAT1_PLAY_YARN ||
                actionId === ACTION_IDS.CAT1_IDLE_RANDOM;
        }
        if (tier === TIERS.CAT2) return actionId === ACTION_IDS.CAT2_NAP_FEEDBACK || actionId === ACTION_IDS.CAT2_IDLE_RANDOM;
        if (tier === TIERS.CAT3) return actionId === ACTION_IDS.CAT3_SLEEP_FEEDBACK || actionId === ACTION_IDS.CAT3_IDLE_RANDOM;
        return false;
    }

    function getHardGateReason(gates: RuntimeGates | null) {
        if (!gates || typeof gates !== 'object') return 'runtime_gate_unavailable';
        if (gates.returnPending) return 'return_pending';
        if (gates.dragPending) return 'drag_pending';
        if (gates.dragging) return 'dragging';
        if (gates.transitionActive) return 'transition_active';
        if (gates.activeIndependentAction) return 'active_independent_action';
        if (!gates.returnBallVisible) return 'return_ball_not_visible';
        if (!gates.validCatRuntime) return 'invalid_cat_runtime';
        if (gates.chatSurfaceDragging) return 'chat_surface_dragging';
        if (gates.yarnDragActive) return 'chat_yarn_dragging';
        if (gates.yarnSettling) return 'chat_yarn_settling';
        if (gates.edgePeekActive) return 'edge_peek_active';
        if (gates.cat1PositionPresentationBusy) return 'cat1_position_presentation_busy';
        return '';
    }

    function getCadenceScore(timestamp: number) {
        var scoreAt = Number(timestamp) || nowMs();
        var anchor = Number(runtimeState.clock.lastActionStartedAt) || runtimeState.enteredAt || scoreAt;
        var elapsedMs = Math.max(0, scoreAt - anchor);
        var progress = Math.min(1, elapsedMs / ACTION_SCORE_POLICY.cadenceRecoveryMs);
        var curveFactor = smoothstep01(progress);
        // A drag that interrupts a just-started response does not receive the
        // runner's completion feedback. Use a deeper floor for that recovery
        // window so the remaining saturated needs cannot turn each following
        // drag into another action. The same continuous cadence curve still
        // recovers naturally; normal completion and the first response keep the
        // established idle rhythm.
        var cadenceFloor = runtimeState.clock.dragInterruptionRecoveryActive
            ? ACTION_SCORE_POLICY.dragInterruptionCadenceFloor
            : ACTION_SCORE_POLICY.cadenceFloor;
        var adjustment = cadenceFloor +
            (ACTION_SCORE_POLICY.cadenceCeiling - cadenceFloor) * curveFactor;
        return {
            elapsedMs: elapsedMs,
            progress: progress,
            curveFactor: curveFactor,
            adjustment: adjustment,
        };
    }

    function directionalActionScore(actionId: string, timestamp: number, cooldownOptions?: CooldownOptions) {
        var fields = runtimeState.fields;
        var config = getActionScoreConfig(actionId);
        var hunger = 100 - fields.satiety;
        var contact = fields.interaction_need;
        var energy = fields.energy;
        var energyDelta = energy - 70;
        var contactDelta = contact - 25;
        var hungerDelta = hunger - 22;
        var baseScore: number;
        if (actionId === ACTION_IDS.CAT1_SOCIAL_PING) {
            baseScore = 34.271 + 0.2542 * contactDelta + 0.2 * energyDelta +
                0.2658 * Math.max(0, -hungerDelta) +
                0.0794 * Math.max(0, 40 - energy) +
                1.5294 * Math.max(0, energy - 75) * clamp01((contact - 43) / 4);
        } else if (actionId === ACTION_IDS.CAT1_SMALL_MOVE || actionId === ACTION_IDS.CAT1_PLAY_YARN) {
            // Moderate input between meals and sustained interaction overlap.
            // Take the stronger contribution instead of counting contact twice.
            var interest = clamp01(Math.min((hungerDelta - 4) / 8, (contact - 20) / 12, energy / 60));
            var surplus = Math.min(44, Math.max(0, contact - 32));
            var shortage = Math.max(0, 12 - contact);
            var movementHunger = Math.min(hungerDelta, 4);
            // Satiety falls with sustained movement. Only count that contribution
            // while there is enough interest and energy to keep moving.
            var exertion = clamp01(Math.min((hungerDelta - 15) / 4, energy / 45, (contact - 20) / 14));
            var activeDemand = (0.2958 + 0.0078 * Math.max(0, energy - 64)) * surplus * clamp01(energy / 46);
            baseScore = 50.0953 + 0.2407 * energyDelta + 0.0895 * Math.max(0, 62 - energy) +
                Math.max(5.7767 * interest + 3.25 * exertion, activeDemand) - 0.17 * movementHunger +
                0.041 * Math.min(contactDelta, 7) - 1.1213 * shortage;
            if (actionId === ACTION_IDS.CAT1_PLAY_YARN) {
                var playDemand = Math.min(18, Math.max(0, contact - 40.2968));
                var activePlay = 0.4032 * playDemand * clamp01((energy - 25) / 47);
                // A meal helps sustain play more when contact is still wanted.
                var satietyBonus = Math.max(0, -hungerDelta / 22) * (1 + 0.25 * clamp01((contact - 20) / 20));
                var playBias = -0.5925 + 0.0215 * contactDelta - 0.1427 * movementHunger - 1.6 * shortage +
                    0.25 * energyDelta + 0.219 * Math.max(0, 70 - energy) * satietyBonus -
                    0.5035 * Math.max(0, energy - 75) + Math.max(3.6935 * interest, activePlay);
                baseScore += playBias;
            }
        } else if (actionId === ACTION_IDS.CAT1_EAT_SNACK) {
            // A tired but full cat gets very little extra pressure to eat.
            var tiredAt = 29.5901;
            var fatigue = (70 - Math.max(energy, tiredAt)) * clamp01(Math.max(hunger / 16, energy / tiredAt));
            baseScore = 34.5548 + 0.4121 * hungerDelta + 0.08 * fatigue + 0.0077 * contactDelta;
        } else {
            baseScore = (actionId === ACTION_IDS.CAT3_SLEEP_FEEDBACK ? 32 : 20) +
                (100 - fields.energy) + 0.03 * (100 - fields.satiety) - 0.12 * fields.interaction_need;
        }
        var threshold = config ? config.threshold : Infinity;
        var needSurplus = baseScore - threshold;
        var needContribution = getNeedContribution(needSurplus);
        var cadence = getCadenceScore(timestamp);
        var cooldown = getActionCooldown(actionId, timestamp, cooldownOptions);
        var intent = getActionIntentContribution(actionId, timestamp);
        var intentCooldownRelief = ACTION_INTENT_POLICY.cooldownRankRelief * intent.curveFactor;
        var cooldownSortRank = cooldown.curveFactor * (1 - intentCooldownRelief);
        var baseEligibilityScore = needContribution + cadence.adjustment + intent.contribution;
        // Need, cadence and intent decide whether the action is warranted.
        // Cooldown stays out of this gate and remains a relative selection
        // signal, so using an action once cannot erase it for several minutes.
        var eligibilityScore = baseEligibilityScore;
        return {
            baseScore: baseScore,
            score: threshold + eligibilityScore,
            threshold: threshold,
            needSurplus: needSurplus,
            needContribution: needContribution,
            cadenceAdjustment: cadence.adjustment,
            cadenceElapsedMs: cadence.elapsedMs,
            cadenceCurveProgress: cadence.progress,
            cadenceCurveFactor: cadence.curveFactor,
            intentLevel: intent.level,
            intentContribution: intent.contribution,
            intentCurveFactor: intent.curveFactor,
            intentReason: intent.reason,
            eligibilityScore: eligibilityScore,
            cooldownApplied: cooldown.active,
            cooldownSortRank: cooldownSortRank,
            intentCooldownRelief: intentCooldownRelief,
            cooldownRemainingMs: cooldown.remainingMs,
            cooldownRecoveryFactor: cooldown.recoveryFactor,
            cooldownCurveFactor: cooldown.curveFactor,
        };
    }

    function idleRandomActionIdForTier(tier: Tier) {
        if (tier === TIERS.CAT1) return ACTION_IDS.CAT1_IDLE_RANDOM;
        if (tier === TIERS.CAT2) return ACTION_IDS.CAT2_IDLE_RANDOM;
        if (tier === TIERS.CAT3) return ACTION_IDS.CAT3_IDLE_RANDOM;
        return '';
    }

    function isIdleRandomTick(triggerTypes: string[]) {
        return !!idleRandomActionIdForTier(runtimeState.tier) &&
            Array.isArray(triggerTypes) &&
            triggerTypes.indexOf(OBSERVATION_TYPES.CAT_ELAPSED) !== -1 &&
            !triggerTypes.some(isUserInteractionObservationType);
    }

    function evaluateIdleRandomCandidate(providers: ActionProviders | undefined, triggerTypes: string[], timestamp: number): Candidate {
        var actionId = idleRandomActionIdForTier(runtimeState.tier);
        var policy = IDLE_RANDOM_POLICY_BY_TIER[runtimeState.tier];
        var candidate: Candidate = {
            actionId: actionId,
            score: null,
            baseScore: null,
            threshold: null,
            needSurplus: null,
            needContribution: null,
            cadenceAdjustment: null,
            cadenceCurveProgress: null,
            cadenceCurveFactor: null,
            intentLevel: null,
            intentContribution: null,
            intentCurveFactor: null,
            intentReason: '',
            eligibilityScore: null,
            cooldownApplied: false,
            cooldownSortRank: 0,
            cooldownRemainingMs: 0,
            cooldownRecoveryFactor: 0,
            cooldownCurveFactor: 0,
            allowed: false,
            reason: '',
            providerDetail: {},
        };
        if (!policy || !isIdleRandomTick(triggerTypes)) {
            candidate.reason = 'not_autonomous_idle_tick';
            return candidate;
        }
        var cooldown = getActionCooldown(actionId, timestamp);
        candidate.cooldownApplied = cooldown.active;
        candidate.cooldownRemainingMs = Math.round(cooldown.remainingMs);
        candidate.cooldownRecoveryFactor = Math.round(cooldown.recoveryFactor * 10000) / 10000;
        candidate.cooldownCurveFactor = Math.round(cooldown.curveFactor * 10000) / 10000;
        if (cooldown.active) {
            candidate.reason = 'hard_cooldown';
            return candidate;
        }
        if (!providers || typeof providers.dryRun !== 'function') {
            candidate.reason = 'provider_unavailable';
            return candidate;
        }
        var providerDecision = providers.dryRun(actionId, {
            source: 'cat-mind-selector-read-only',
        }) || {};
        candidate.providerDetail = sanitizeDetail(providerDecision.detail);
        if (providerDecision.allowed !== true) {
            candidate.reason = typeof providerDecision.reason === 'string'
                ? providerDecision.reason
                : 'provider_rejected';
            return candidate;
        }
        if (Math.random() >= policy.tickChance) {
            candidate.reason = 'chance_miss';
            return candidate;
        }
        candidate.allowed = true;
        candidate.reason = 'allowed';
        return candidate;
    }

    function getActionScoreSnapshot(timestamp: number, cooldownOptions?: CooldownOptions) {
        var snapshotAt = Number.isFinite(Number(timestamp)) ? Number(timestamp) : nowMs();
        return [
            ACTION_IDS.CAT1_SOCIAL_PING,
            ACTION_IDS.CAT1_EAT_SNACK,
            ACTION_IDS.CAT1_SMALL_MOVE,
            ACTION_IDS.CAT1_PLAY_YARN,
            ACTION_IDS.CAT2_NAP_FEEDBACK,
            ACTION_IDS.CAT3_SLEEP_FEEDBACK,
        ].map(function (actionId) {
            var scoring = directionalActionScore(actionId, snapshotAt, cooldownOptions);
            return {
                actionId: actionId,
                baseScore: Math.round(scoring.baseScore * 100) / 100,
                score: Math.round(scoring.score * 100) / 100,
                threshold: scoring.threshold,
                needSurplus: Math.round(scoring.needSurplus * 100) / 100,
                needContribution: Math.round(scoring.needContribution * 100) / 100,
                cadenceAdjustment: Math.round(scoring.cadenceAdjustment * 100) / 100,
                cadenceElapsedMs: Math.round(scoring.cadenceElapsedMs),
                cadenceCurveProgress: Math.round(scoring.cadenceCurveProgress * 10000) / 10000,
                cadenceCurveFactor: Math.round(scoring.cadenceCurveFactor * 10000) / 10000,
                intentLevel: Math.round(scoring.intentLevel * 10000) / 10000,
                intentContribution: Math.round(scoring.intentContribution * 100) / 100,
                intentCurveFactor: Math.round(scoring.intentCurveFactor * 10000) / 10000,
                intentReason: scoring.intentReason,
                eligibilityScore: Math.round(scoring.eligibilityScore * 100) / 100,
                cooldownApplied: scoring.cooldownApplied,
                cooldownSortRank: Math.round(scoring.cooldownSortRank * 10000) / 10000,
                cooldownRemainingMs: Math.round(scoring.cooldownRemainingMs),
                cooldownRecoveryFactor: Math.round(scoring.cooldownRecoveryFactor * 10000) / 10000,
                cooldownCurveFactor: Math.round(scoring.cooldownCurveFactor * 10000) / 10000,
            };
        });
    }

    function hasFreshIntentFor(actionId: string, timestamp: number) {
        return getDecayedActionIntentLevel(runtimeState.actionIntentEvidence[actionId], timestamp) >= 0.05;
    }

    function hasFreshActionIntent(timestamp: number) {
        if (!runtimeState.actionIntentEvidence || typeof runtimeState.actionIntentEvidence !== 'object') {
            return false;
        }
        return Object.keys(runtimeState.actionIntentEvidence).some(function (actionId) {
            return hasFreshIntentFor(actionId, timestamp);
        });
    }

    function appendUniqueTrigger(target: string[], type: string) {
        if (!Array.isArray(target) || typeof type !== 'string' || !type) return;
        if (target.indexOf(type) === -1) target.push(type);
    }

    function deferUserDecisionTriggers(triggerTypes: string[]) {
        var scheduler = runtimeState.scheduler;
        (Array.isArray(triggerTypes) ? triggerTypes : []).forEach(function (type) {
            if (isUserInteractionObservationType(type)) {
                appendUniqueTrigger(scheduler.deferredTriggers, type);
            }
        });
    }

    function queueDeferredDecisionIfNeeded() {
        if (!runtimeState.active || typeof window.setTimeout !== 'function') return false;
        var scheduler = runtimeState.scheduler;
        var deferred = scheduler.deferredTriggers.slice();
        scheduler.deferredTriggers = [];
        if (scheduler.providerRecheckNeeded && hasFreshActionIntent(nowMs())) {
            appendUniqueTrigger(deferred, 'provider_availability_changed');
        }
        if (!deferred.length) return false;
        deferred.forEach(function (type) {
            appendUniqueTrigger(scheduler.pendingTriggers, type);
        });
        if (scheduler.queued) return true;
        scheduler.queued = true;
        window.setTimeout(evaluateQueuedDecision, 0);
        return true;
    }

    function expireStaleActionRequest(timestamp: number) {
        var scheduler = runtimeState.scheduler;
        var pending = scheduler.pendingActionRequest;
        if (!pending) return false;
        var acceptedAt = Number(pending.acceptedAt);
        var requestedAt = Number(pending.timestamp);
        var anchor = Number.isFinite(acceptedAt) && acceptedAt > 0 ? acceptedAt : requestedAt;
        if (!Number.isFinite(anchor)) anchor = timestamp;
        var leaseMs = Number.isFinite(acceptedAt) && acceptedAt > 0
            ? ACTION_ACCEPTED_START_LEASE_MS
            : ACTION_REQUEST_LEASE_MS;
        if (timestamp - anchor < leaseMs) return false;
        clearActionRequestLeaseTimer();
        scheduler.pendingActionRequest = null;
        scheduler.lastProtocolFailure = {
            type: Number.isFinite(acceptedAt) && acceptedAt > 0
                ? 'accepted_not_started_timeout'
                : 'request_unacknowledged_timeout',
            requestId: pending.requestId,
            actionId: pending.actionId,
            runId: pending.runId || '',
            timestamp: timestamp,
        };
        updateDecisionExecution({
            state: 'protocol_timeout',
            reason: scheduler.lastProtocolFailure.type,
            requestId: pending.requestId,
            actionId: pending.actionId,
            runId: pending.runId || '',
            timestamp: timestamp,
        });
        emitStateChange('action-protocol-failure', clonePlain(scheduler.lastProtocolFailure));
        return true;
    }

    function evaluateQueuedDecision() {
        var scheduler = runtimeState.scheduler;
        var triggerTypes = scheduler.pendingTriggers.slice();
        scheduler.pendingTriggers = [];
        scheduler.queued = false;
        scheduler.lastEvaluatedAt = nowMs();
        pruneExpiredActionCooldowns(scheduler.lastEvaluatedAt);
        if (!runtimeState.active) {
            return;
        }

        expireStaleActionRequest(scheduler.lastEvaluatedAt);
        if (scheduler.providerRecheckNeeded && !hasFreshActionIntent(scheduler.lastEvaluatedAt)) {
            scheduler.providerRecheckNeeded = false;
        }

        if (scheduler.pendingActionRequest) {
            deferUserDecisionTriggers(triggerTypes);
            recordDecision({
                trigger: 'queued',
                triggerTypes: triggerTypes,
                outcome: ACTION_IDS.QUIET,
                reason: 'action_request_pending',
                timestamp: scheduler.lastEvaluatedAt,
                candidates: [],
                request: scheduler.pendingActionRequest,
            });
            return;
        }

        if (scheduler.activeAction) {
            deferUserDecisionTriggers(triggerTypes);
            recordDecision({
                trigger: 'queued',
                triggerTypes: triggerTypes,
                outcome: ACTION_IDS.QUIET,
                reason: 'active_action_pending',
                timestamp: scheduler.lastEvaluatedAt,
                candidates: [],
                request: scheduler.activeAction,
            });
            return;
        }

        if (scheduler.postActionSettle) {
            deferUserDecisionTriggers(triggerTypes);
            var settledAction = scheduler.postActionSettle;
            scheduler.postActionSettle = null;
            recordDecision({
                trigger: 'queued',
                triggerTypes: triggerTypes,
                outcome: ACTION_IDS.STAY_IDLE,
                reason: 'post_action_settle',
                timestamp: scheduler.lastEvaluatedAt,
                candidates: [],
                request: settledAction,
            });
            queueDeferredDecisionIfNeeded();
            return;
        }

        if (scheduler.deferredTriggers.length) {
            scheduler.deferredTriggers.forEach(function (type) {
                appendUniqueTrigger(triggerTypes, type);
            });
            scheduler.deferredTriggers = [];
        }

        var providers = window.NekoCatMindActionProviders;
        var gates = providers && typeof providers.getRuntimeGateSnapshot === 'function'
            ? providers.getRuntimeGateSnapshot()
            : null;
        var hardGateReason = getHardGateReason(gates);
        var base: Omit<Decision, 'candidates' | 'request'> & { candidates: Candidate[]; request?: ActionRequest } = {
            trigger: 'queued',
            outcome: hardGateReason ? ACTION_IDS.QUIET : ACTION_IDS.STAY_IDLE,
            reason: hardGateReason || 'no_eligible_candidate',
            timestamp: scheduler.lastEvaluatedAt,
            gates: clonePlain(gates) || {},
            candidates: [],
        };
        if (hardGateReason) {
            deferUserDecisionTriggers(triggerTypes);
            if (hasFreshActionIntent(scheduler.lastEvaluatedAt)) {
                scheduler.providerRecheckNeeded = true;
            }
            recordDecision(base);
            return;
        }

        // A provider may become ready after an invitation. Work stays quiet on
        // clock ticks and never replaces an offered activity with an idle one.
        var workIntentOnly = false;
        if (window.AvatarRuntimeHost?.getWorkPose?.()) {
            var direct = triggerTypes.some(isUserInteractionObservationType);
            if (!direct && (!scheduler.providerRecheckNeeded || triggerTypes.every(isClockObservationType))) {
                base.reason = 'quiet_work';
                recordDecision(base);
                return;
            }
            workIntentOnly = !direct || triggerTypes.includes(OBSERVATION_TYPES.CHAT_YARN_DRAG_COMPLETED);
        }

        // 排在硬闸门之后、且合并完 deferredTriggers 之后：既不盖掉硬闸门原因，
        // 也不会把此前被延后的用户触发再多压一个窗口。
        var lastConfirmedActionStartedAt = Number(runtimeState.clock.lastConfirmedActionStartedAt) || 0;
        var sinceLastActionStarted = scheduler.lastEvaluatedAt - lastConfirmedActionStartedAt;
        if (lastConfirmedActionStartedAt &&
            sinceLastActionStarted >= 0 &&
            sinceLastActionStarted < ACTION_START_BURST_GUARD_MS &&
            !triggerTypes.some(isUserInteractionObservationType) &&
            !hasFreshActionIntent(scheduler.lastEvaluatedAt)) {
            base.reason = 'action_start_burst_guard';
            recordDecision(base);
            return;
        }

        var selectedCandidate: Candidate | null = null;
        if (!workIntentOnly) {
            var idleRandomCandidate = evaluateIdleRandomCandidate(providers, triggerTypes, scheduler.lastEvaluatedAt);
            base.candidates.push(idleRandomCandidate);
            if (idleRandomCandidate.allowed) {
                selectedCandidate = idleRandomCandidate;
                base.outcome = idleRandomCandidate.actionId;
                base.reason = 'idle_random_candidate';
            }
        }

        var actionIds = selectedCandidate ? [] : [
            ACTION_IDS.CAT1_SOCIAL_PING,
            ACTION_IDS.CAT1_EAT_SNACK,
            ACTION_IDS.CAT1_SMALL_MOVE,
            ACTION_IDS.CAT1_PLAY_YARN,
            ACTION_IDS.CAT2_NAP_FEEDBACK,
            ACTION_IDS.CAT3_SLEEP_FEEDBACK,
        ];
        actionIds.forEach(function (actionId) {
            if (workIntentOnly && !hasFreshIntentFor(actionId, scheduler.lastEvaluatedAt)) return;
            var candidate: Candidate = {
                actionId: actionId,
                score: null,
                baseScore: null,
                threshold: null,
                needSurplus: null,
                needContribution: null,
                cadenceAdjustment: null,
                cadenceCurveProgress: null,
                cadenceCurveFactor: null,
                intentLevel: null,
                intentContribution: null,
                intentCurveFactor: null,
                intentReason: '',
                eligibilityScore: null,
                cooldownApplied: false,
                cooldownSortRank: 0,
                cooldownRemainingMs: 0,
                cooldownRecoveryFactor: 0,
                cooldownCurveFactor: 0,
                allowed: false,
                reason: '',
                providerDetail: {},
            };
            if (!isActionTierAllowed(actionId, runtimeState.tier)) {
                candidate.reason = 'tier_not_allowed';
            } else if (!providers || typeof providers.dryRun !== 'function') {
                candidate.reason = 'provider_unavailable';
            } else {
                var providerDecision = providers.dryRun(actionId, { source: 'cat-mind-selector-read-only' }) || {};
                candidate.providerDetail = sanitizeDetail(providerDecision.detail);
                if (providerDecision.allowed !== true) {
                    candidate.reason = typeof providerDecision.reason === 'string'
                        ? providerDecision.reason
                        : 'provider_rejected';
                    if (hasFreshIntentFor(actionId, scheduler.lastEvaluatedAt)) {
                        scheduler.providerRecheckNeeded = true;
                    }
                } else {
                    var scoring = directionalActionScore(actionId, scheduler.lastEvaluatedAt);
                    candidate.baseScore = Math.round(scoring.baseScore * 100) / 100;
                    candidate.threshold = scoring.threshold;
                    candidate.needSurplus = Math.round(scoring.needSurplus * 100) / 100;
                    candidate.needContribution = Math.round(scoring.needContribution * 100) / 100;
                    candidate.cadenceAdjustment = Math.round(scoring.cadenceAdjustment * 100) / 100;
                    candidate.cadenceCurveProgress = Math.round(scoring.cadenceCurveProgress * 10000) / 10000;
                    candidate.cadenceCurveFactor = Math.round(scoring.cadenceCurveFactor * 10000) / 10000;
                    candidate.intentLevel = Math.round(scoring.intentLevel * 10000) / 10000;
                    candidate.intentContribution = Math.round(scoring.intentContribution * 100) / 100;
                    candidate.intentCurveFactor = Math.round(scoring.intentCurveFactor * 10000) / 10000;
                    candidate.intentReason = scoring.intentReason;
                    candidate.eligibilityScore = Math.round(scoring.eligibilityScore * 100) / 100;
                    candidate.cooldownApplied = scoring.cooldownApplied;
                    candidate.cooldownSortRank = Math.round(scoring.cooldownSortRank * 10000) / 10000;
                    candidate.cooldownRemainingMs = Math.round(scoring.cooldownRemainingMs);
                    candidate.cooldownRecoveryFactor = Math.round(scoring.cooldownRecoveryFactor * 10000) / 10000;
                    candidate.cooldownCurveFactor = Math.round(scoring.cooldownCurveFactor * 10000) / 10000;
                    candidate.score = Math.round(scoring.score * 100) / 100;
                    if (candidate.eligibilityScore >= 0) {
                        candidate.allowed = true;
                        candidate.reason = 'allowed';
                    } else {
                        candidate.reason = 'below_threshold';
                    }
                }
            }
            base.candidates.push(candidate);
        });
        var allowed = base.candidates.filter(function (candidate): candidate is Candidate & { eligibilityScore: number } {
            return candidate.allowed &&
                candidate.actionId !== ACTION_IDS.CAT1_IDLE_RANDOM &&
                candidate.actionId !== ACTION_IDS.CAT2_IDLE_RANDOM &&
                candidate.actionId !== ACTION_IDS.CAT3_IDLE_RANDOM;
        });
        if (!selectedCandidate && allowed.length) {
            allowed.sort(function (left, right) {
                if (left.cooldownSortRank !== right.cooldownSortRank) {
                    return left.cooldownSortRank - right.cooldownSortRank;
                }
                if (right.eligibilityScore !== left.eligibilityScore) {
                    return right.eligibilityScore - left.eligibilityScore;
                }
                return getActionTieBreakIndex(left.actionId) - getActionTieBreakIndex(right.actionId);
            });
            selectedCandidate = allowed[0];
            base.outcome = selectedCandidate.actionId;
            base.reason = 'read_only_candidate';
        } else if (!selectedCandidate && base.candidates.some(function (candidate) { return candidate.reason === 'below_threshold'; })) {
            base.reason = 'below_action_threshold';
        }
        base.triggerTypes = triggerTypes;
        if (selectedCandidate) {
            var request = createActionRequest(base.outcome, selectedCandidate, triggerTypes, scheduler.lastEvaluatedAt);
            scheduler.pendingActionRequest = Object.assign({}, request);
            armActionRequestLeaseTimer(scheduler.pendingActionRequest);
            base.reason = 'action_request_dispatched';
            base.request = request;
        }
        recordDecision(base);
        var isCurrentRequest = !!base.request && runtimeState.active &&
            runtimeState.scheduler.pendingActionRequest &&
            runtimeState.scheduler.pendingActionRequest.requestId === base.request.requestId;
        if (base.request &&
            isCurrentRequest) {
            dispatchRuntimeEvent(EVENT_NAMES.ACTION_REQUEST, clonePlain(base.request));
        }
    }

    function scheduleDecision(observation: Observation) {
        if (!runtimeState.active) return;
        var scheduler = runtimeState.scheduler;
        var type = observation && typeof observation.type === 'string' ? observation.type : 'unknown';
        if (scheduler.pendingTriggers.indexOf(type) === -1) scheduler.pendingTriggers.push(type);
        if (scheduler.queued || typeof window.setTimeout !== 'function') return;
        scheduler.queued = true;
        window.setTimeout(evaluateQueuedDecision, 0);
    }

    function shouldScheduleDecisionForObservation(observation: Observation) {
        var type = observation && typeof observation.type === 'string' ? observation.type : '';
        // Global activity only updates the shared clock. It must
        // not create an unrelated ordinary CAT1 action opportunity.
        if (type === OBSERVATION_TYPES.GLOBAL_USER_ACTIVITY) {
            return false;
        }
        // Formal native-window facts are consumed directly by dedicated
        // renderer presentations. Keep the high-frequency sensing stream in
        // Cat Mind's observable context, but never turn it into an unrelated
        // ordinary CAT1 action opportunity. Other sources using this broad
        // observation type, such as return-ball state, keep their established
        // asynchronous decision semantics.
        if (type === OBSERVATION_TYPES.DESKTOP_OCCLUSION_OR_LAYER_CHANGE &&
            observation.source === 'desktop-window-sensing') {
            return false;
        }
        // These two events close the existing walk-to-yarn local presentation
        // tail (one 25% play / otherwise stretch). They remain full Cat Mind
        // observations for fields, recent events, and debug. They may only
        // wake a previously provider-blocked explicit intent; they never become
        // candidates or create a standalone walk/stretch action opportunity.
        if (type === OBSERVATION_TYPES.CAT1_WALK_DONE_NEAR_CHAT ||
            type === OBSERVATION_TYPES.CAT1_STRETCH_DONE_NEAR_CHAT) {
            return runtimeState.scheduler.deferredTriggers.length > 0 ||
                (runtimeState.scheduler.providerRecheckNeeded &&
                    hasFreshActionIntent(observation && observation.timestamp));
        }
        if (type === OBSERVATION_TYPES.CAT1_LOCAL_PLAY_DONE ||
            type === OBSERVATION_TYPES.CAT1_LOCAL_PLAY_CANCELLED) {
            return false;
        }
        // 短时间内连续 hover 的反馈与决策共用同一窗口，旧时间戳不回拨。
        if (type === OBSERVATION_TYPES.CAT_HOVER_REACTION) {
            var hoverAt = Number(observation.timestamp) || 0;
            var lastHoverAt = Number(runtimeState.lastHoverScheduledAt) || 0;
            if (lastHoverAt && hoverAt - lastHoverAt < HOVER_DEDUPE_WINDOW_MS) {
                return false;
            }
            runtimeState.lastHoverScheduledAt = hoverAt;
        }
        return true;
    }

    function shouldSkipDetailValue(value: unknown) {
        return !!(
            value &&
            typeof value === 'object' &&
            (
                (value as Partial<Node>).nodeType ||
                value === window ||
                typeof (value as Partial<EventTarget>).addEventListener === 'function' ||
                typeof (value as Partial<EventTarget>).dispatchEvent === 'function'
            )
        );
    }

    function sanitizeValue(value: unknown, depth: number): JsonValue | undefined {
        if (value === null || value === undefined) {
            return value;
        }
        if (typeof value === 'string' || typeof value === 'boolean') {
            return value;
        }
        if (typeof value === 'number') {
            return Number.isFinite(value) ? value : null;
        }
        if (depth > 2 || shouldSkipDetailValue(value)) {
            return undefined;
        }
        if (Array.isArray(value)) {
            return value.slice(0, 12).map(function (item: unknown) {
                return sanitizeValue(item, depth + 1);
            }).filter(function (item) {
                return item !== undefined;
            });
        }
        if (typeof value === 'object') {
            var result: Record<string, JsonValue> = {};
            Object.keys(value).slice(0, 24).forEach(function (key) {
                if (key === 'button' || key === 'container' || key === 'originalEvent' || key === 'target') {
                    return;
                }
                var sanitized = sanitizeValue((value as Record<string, unknown>)[key], depth + 1);
                if (sanitized !== undefined) {
                    result[key] = sanitized;
                }
            });
            return result;
        }
        return undefined;
    }

    function sanitizeDetail(detail: unknown): Report {
        if (!detail || typeof detail !== 'object') {
            return {};
        }
        var sanitized = sanitizeValue(detail, 0);
        return sanitized && typeof sanitized === 'object' && !Array.isArray(sanitized) ? sanitized : {};
    }

    function normalizeObservationPayload(payload: Report): Observation | null {
        if (!payload || typeof payload !== 'object') {
            return null;
        }
        var type = typeof payload.type === 'string' ? payload.type : '';
        if (!type || !isKnownObservationType(type)) {
            return null;
        }
        var detail = sanitizeDetail(payload.detail || {});
        var tier = normalizeTier(payload.tier || detail.tier || runtimeState.tier);
        var timestamp = Number(payload.timestamp || detail.timestamp);
        if (!Number.isFinite(timestamp)) {
            timestamp = nowMs();
        }
        return {
            type: type,
            source: typeof payload.source === 'string' && payload.source
                ? payload.source
                : (typeof detail.source === 'string' && detail.source ? detail.source : 'cat-mind'),
            tier: tier,
            timestamp: timestamp,
            detail: detail,
        };
    }

    function isPlayTerminal(type: string) {
        return type === OBSERVATION_TYPES.PLAY_DONE ||
            type === OBSERVATION_TYPES.PLAY_CANCELLED ||
            type === OBSERVATION_TYPES.CAT1_LOCAL_PLAY_DONE ||
            type === OBSERVATION_TYPES.CAT1_LOCAL_PLAY_CANCELLED;
    }

    function observationKey(observation: Observation) {
        if (!observation) {
            return '';
        }
        var detail = observation.detail || {};
        var requestIdentity = detail.activityId || detail.runId || detail.requestId ||
            (observation.type === OBSERVATION_TYPES.CHAT_YARN_DRAG_COMPLETED && detail.sessionId) || '';
        if (requestIdentity) {
            // Local and scheduled play share a playback identity. The first
            // terminal owns cost, relief, emotion and intent consumption.
            return [
                isPlayTerminal(observation.type) ? 'play-terminal' : observation.type,
                runtimeState.enteredAt,
                requestIdentity,
            ].join('|');
        }
        return [
            observation.type,
            observation.source,
            observation.tier,
            observation.timestamp,
            detail.reason || '',
            detail.action || '',
        ].join('|');
    }

    function rememberObservationKey(observation: Observation) {
        var key = observationKey(observation);
        var detail = observation.detail;
        if (isPlayTerminal(observation.type) && (detail.activityId || detail.runId || detail.requestId)) {
            // A delayed renderer result can outlive both bounded history buffers.
            if (runtimeState.settledPlayKeys.has(key)) return true;
            runtimeState.settledPlayKeys.add(key);
            return false;
        }
        if (!key) {
            return false;
        }
        if (runtimeState.seenEventKeys.indexOf(key) !== -1) {
            return true;
        }
        runtimeState.seenEventKeys.push(key);
        if (runtimeState.seenEventKeys.length > SEEN_EVENT_LIMIT) {
            runtimeState.seenEventKeys.splice(0, runtimeState.seenEventKeys.length - SEEN_EVENT_LIMIT);
        }
        return false;
    }

    function categorizeObservation(type: string) {
        if (type === OBSERVATION_TYPES.DRAG_START ||
            type === OBSERVATION_TYPES.DRAG_END ||
            type === OBSERVATION_TYPES.DRAG_CANCELLED ||
            type === OBSERVATION_TYPES.RAPID_DRAG ||
            type === OBSERVATION_TYPES.CAT_HOVER_REACTION ||
            type === OBSERVATION_TYPES.CAT_LOCAL_TEXT_RECEIVED ||
            type === OBSERVATION_TYPES.GLOBAL_USER_ACTIVITY ||
            type === OBSERVATION_TYPES.CHAT_YARN_DRAG_COMPLETED ||
            type === OBSERVATION_TYPES.THOUGHT_BUBBLE_POP ||
            type === OBSERVATION_TYPES.RETURN_CLICK) {
            return 'user';
        }
        if (type === OBSERVATION_TYPES.CHAT_MINIMIZED_VISIBLE ||
            type === OBSERVATION_TYPES.CHAT_MINIMIZED_MOVED_FAR ||
            type === OBSERVATION_TYPES.CHAT_COMPACT_SURFACE_VISIBLE ||
            type === OBSERVATION_TYPES.CHAT_EXPANDED ||
            type === OBSERVATION_TYPES.CHAT_IDLE_DOCKED_NEAR_CAT ||
            type === OBSERVATION_TYPES.DESKTOP_OCCLUSION_OR_LAYER_CHANGE) {
            return 'window';
        }
        if (type === OBSERVATION_TYPES.SOCIAL_PING_DONE ||
            type === OBSERVATION_TYPES.SOCIAL_PING_FAILED ||
            type === OBSERVATION_TYPES.SMALL_MOVE_DONE ||
            type === OBSERVATION_TYPES.SMALL_MOVE_CANCELLED ||
            type === OBSERVATION_TYPES.EAT_DONE ||
            type === OBSERVATION_TYPES.EAT_CANCELLED ||
            type === OBSERVATION_TYPES.PLAY_DONE ||
            type === OBSERVATION_TYPES.PLAY_CANCELLED ||
            type === OBSERVATION_TYPES.CAT1_IDLE_RANDOM_DONE ||
            type === OBSERVATION_TYPES.CAT1_IDLE_RANDOM_CANCELLED ||
            type === OBSERVATION_TYPES.CAT2_IDLE_RANDOM_DONE ||
            type === OBSERVATION_TYPES.CAT2_IDLE_RANDOM_CANCELLED ||
            type === OBSERVATION_TYPES.CAT3_IDLE_RANDOM_DONE ||
            type === OBSERVATION_TYPES.CAT3_IDLE_RANDOM_CANCELLED ||
            type === OBSERVATION_TYPES.SLEEP_FEEDBACK_DONE ||
            type === OBSERVATION_TYPES.SLEEP_FEEDBACK_FAILED ||
            type === OBSERVATION_TYPES.ACTION_INTERRUPTED_BY_DRAG ||
            type === OBSERVATION_TYPES.ACTION_INTERRUPTED_BY_RETURN ||
            type === OBSERVATION_TYPES.ACTION_INTERRUPTED_BY_TIER_CHANGE) {
            return 'action_result';
        }
        if (type === OBSERVATION_TYPES.CAT1_WALK_DONE_NEAR_CHAT ||
            type === OBSERVATION_TYPES.CAT1_STRETCH_DONE_NEAR_CHAT ||
            type === OBSERVATION_TYPES.CAT1_LOCAL_PLAY_DONE ||
            type === OBSERVATION_TYPES.CAT1_LOCAL_PLAY_CANCELLED ||
            type === OBSERVATION_TYPES.CAT1_COMPACT_TOP_EDGE_DONE ||
            type === OBSERVATION_TYPES.CAT1_COMPACT_TOP_EDGE_DROP ||
            type === OBSERVATION_TYPES.EDGE_PEEK_AFTER_DRAG ||
            type === OBSERVATION_TYPES.TIER_CHANGED ||
            type === OBSERVATION_TYPES.TIER_DEMOTED_BY_DRAG) {
            return 'presentation';
        }
        return 'time';
    }

    function isClockObservationType(type: string) {
        return type === OBSERVATION_TYPES.CAT_ELAPSED ||
            type === OBSERVATION_TYPES.INACTIVE_ELAPSED ||
            type === OBSERVATION_TYPES.SINCE_LAST_ACTION;
    }

    function isUserInteractionObservationType(type: string) {
        return type === OBSERVATION_TYPES.DRAG_START ||
            type === OBSERVATION_TYPES.DRAG_END ||
            type === OBSERVATION_TYPES.DRAG_CANCELLED ||
            type === OBSERVATION_TYPES.RAPID_DRAG ||
            type === OBSERVATION_TYPES.CAT_HOVER_REACTION ||
            type === OBSERVATION_TYPES.CAT_LOCAL_TEXT_RECEIVED ||
            type === OBSERVATION_TYPES.CHAT_YARN_DRAG_COMPLETED ||
            type === OBSERVATION_TYPES.THOUGHT_BUBBLE_POP;
    }

    function recordsUserActivity(type: string) {
        return type === OBSERVATION_TYPES.GLOBAL_USER_ACTIVITY ||
            isUserInteractionObservationType(type);
    }

    function recordCatInteraction(timestamp: number) {
        if (timestamp < runtimeState.enteredAt) return;
        var times = runtimeState.recentCatInteractionTimes;
        times.push(timestamp);
        times.sort(function (left, right) { return left - right; });
        if (times.length > RECENT_CAT_INTERACTION_LIMIT) times.shift();
    }

    function getReturnEpisodeAccumulator() {
        if (!runtimeState.returnEpisodeAccumulator ||
            typeof runtimeState.returnEpisodeAccumulator !== 'object') {
            runtimeState.returnEpisodeAccumulator = createReturnEpisodeAccumulator();
        }
        return runtimeState.returnEpisodeAccumulator;
    }

    function resetReturnEpisodeActiveChapter(accumulator: EpisodeAccumulator) {
        accumulator.activeChapter = {
            interactionSeen: false,
            activityKinds: [],
        };
    }

    function getReturnEpisodeActivityKinds(activeChapter: ActiveChapter) {
        var kinds = activeChapter && Array.isArray(activeChapter.activityKinds)
            ? activeChapter.activityKinds
            : [];
        return RETURN_EPISODE_ACTIVITY_ORDER.filter(function (actionId) {
            return kinds.indexOf(actionId) !== -1;
        });
    }

    function getReturnEpisodeHighlight(activityKinds: string[]) {
        if (!Array.isArray(activityKinds) || activityKinds.length !== 1) {
            return '';
        }
        return RETURN_EPISODE_HIGHLIGHTS[activityKinds[0]] || '';
    }

    function recordReturnEpisodeInteraction() {
        getReturnEpisodeAccumulator().activeChapter.interactionSeen = true;
    }

    function recordReturnEpisodeActionDone(actionId: string) {
        var accumulator = getReturnEpisodeAccumulator();
        var activeChapter = accumulator.activeChapter;
        if (RETURN_EPISODE_ACTIVITY_ORDER.indexOf(actionId) !== -1) {
            if (activeChapter.activityKinds.indexOf(actionId) === -1) {
                activeChapter.activityKinds.push(actionId);
            }
            return;
        }
        if (actionId !== ACTION_IDS.CAT2_NAP_FEEDBACK &&
            actionId !== ACTION_IDS.CAT3_SLEEP_FEEDBACK) {
            return;
        }

        var activityKinds = getReturnEpisodeActivityKinds(activeChapter);
        if (activityKinds.length) {
            accumulator.lastRest = {
                hadActivityBeforeRest: true,
                highlight: activityKinds.length === 1 ? activityKinds[0] : null,
            };
            resetReturnEpisodeActiveChapter(accumulator);
            return;
        }
        if (activeChapter.interactionSeen || !accumulator.lastRest) {
            accumulator.lastRest = {
                hadActivityBeforeRest: false,
                highlight: null,
            };
            resetReturnEpisodeActiveChapter(accumulator);
        }
    }

    function buildReturnEpisode(): Episode | null {
        var accumulator = getReturnEpisodeAccumulator();
        var activeChapter = accumulator.activeChapter || {};
        var activityKinds = getReturnEpisodeActivityKinds(activeChapter);
        var highlight = getReturnEpisodeHighlight(activityKinds);
        if (activityKinds.length) {
            var activityEpisode: Episode = { kind: 'activity' };
            if (highlight) activityEpisode.highlight = highlight;
            return activityEpisode;
        }
        if (activeChapter.interactionSeen) {
            return null;
        }
        var lastRest = accumulator.lastRest;
        if (!lastRest || typeof lastRest !== 'object') {
            return null;
        }
        if (lastRest.hadActivityBeforeRest === true) {
            var restAfterActivity: Episode = { kind: 'rest_after_activity' };
            var restHighlight = RETURN_EPISODE_HIGHLIGHTS[lastRest.highlight!] || '';
            if (restHighlight) restAfterActivity.highlight = restHighlight;
            return restAfterActivity;
        }
        return { kind: 'rested' };
    }

    function getReturnEpisodeDebugSnapshot() {
        var accumulator = getReturnEpisodeAccumulator();
        return {
            activeChapter: clonePlain(accumulator.activeChapter) || createReturnEpisodeAccumulator().activeChapter,
            lastRest: clonePlain(accumulator.lastRest),
            preview: clonePlain(buildReturnEpisode()),
        };
    }

    // One clock per cat session. The emotion model has no access to action
    // scheduling, physical costs, DOM owners or animation lifetimes.
    function createEmotionModel(): RuntimeState['emotions'] {
        var base = { happy: 10, angry: 0, sad: 0 };
        var anchorAt = 0;
        var originalSteps = 0;
        var durationMs = 0;

        // The extra point takes an exact tie below the inclusive threshold.
        function stepsToHappy(values: Emotions) {
            var peak = Math.max(values.angry, values.sad);
            return Math.max(0, Math.floor(peak - Math.max(20, values.happy)) + 1);
        }

        function decayDuration(steps: number) {
            return originalSteps ? steps * durationMs / originalSteps : 0;
        }

        function read(timestamp: number) {
            var elapsed = Math.max(0, timestamp - anchorAt);
            var steps = stepsToHappy(base);
            var end = decayDuration(steps);
            var loss = elapsed < end
                ? Math.floor(elapsed * originalSteps / durationMs)
                : steps + (elapsed - end) * 2 / 1000;
            return {
                happy: base.happy,
                angry: Math.max(0, base.angry - loss),
                sad: Math.max(0, base.sad - loss),
            };
        }

        function appearance(values: Emotions): Appearance {
            var name: Mood = 'happy';
            if (stepsToHappy(values)) name = values.angry >= values.sad ? 'angry' : 'sad';
            return {
                name: name,
                sadVariant: name !== 'sad' ? '' : values.sad >= 70 ? 'cry' : values.sad >= 40 ? 'sad_2' : 'sad',
            };
        }

        function apply(timestamp: number, delta: Emotions): 'angry' | 'sad' | 'calm' | '' {
            var at = Math.max(anchorAt, timestamp);
            var current = read(at);
            var wasNegative = stepsToHappy(current) > 0;
            var next = {
                happy: Math.max(0, Math.min(40, current.happy + delta.happy)),
                angry: Math.max(0, Math.min(100, current.angry + delta.angry)),
                sad: Math.max(0, Math.min(100, current.sad + delta.sad)),
            };
            var steps = stepsToHappy(next);
            if (steps && delta.angry <= 0 && delta.sad <= 0) {
                // Relief retains the interval and fractional progress of the current step.
                base.happy = next.happy;
                base.angry = Math.max(0, base.angry + delta.angry);
                base.sad = Math.max(0, base.sad + delta.sad);
                return '';
            }
            base = next;
            anchorAt = at;
            originalSteps = steps;
            var peak = Math.max(next.angry, next.sad);
            durationMs = !steps ? 0 : peak >= 70 ? 360000 : peak >= 40 ? 180000 : 90000;
            // 'calm' means relief restored happiness; an already happy cat has no change.
            return delta.angry > 0 ? 'angry' : delta.sad > 0 ? 'sad' : wasNegative ? 'calm' : '';
        }

        // Expose the same end point used by read(), including partial relief.
        // The renderer may refresh an idle loop without scheduling a decision.
        function idleMoodUntil() {
            return originalSteps ? anchorAt + Math.ceil(decayDuration(stepsToHappy(base))) : 0;
        }

        return { read: read, appearance: appearance, apply: apply, idleMoodUntil: idleMoodUntil };
    }

    var EMOTION_FEEDBACK = Object.freeze({
        hover: { happy: 2, angry: -1, sad: -2 },
        reassure: { happy: 24, angry: -6, sad: -8 },
        rapid: { happy: -8, angry: 14, sad: 0 },
        tiredOrInterrupted: { happy: -8, angry: 16, sad: 0 },
        offer: { happy: 4, angry: -2, sad: -4 },
        eat: { happy: 6, angry: -2, sad: -3 },
        play: { happy: 24, angry: -6, sad: -10 },
    });

    function getAppearanceState() {
        var model = runtimeState.emotions;
        return model.appearance(model.read(nowMs()));
    }

    function applyEmotionFeedback(timestamp: number, delta: Emotions) {
        var cause = runtimeState.emotions.apply(timestamp, delta);
        dispatchRuntimeEvent(EVENT_NAMES.EMOTION_FEEDBACK, {
            cause: cause, tier: runtimeState.tier, idleMoodUntil: runtimeState.emotions.idleMoodUntil()
        });
    }

    // Renderer-only facts have no scheduler trigger, intent or action result.
    function recordCatImpact(velocityChange: number) {
        if (!runtimeState.active) return;
        var q = clamp01((velocityChange - 1700) / 700);
        if (!q) return;
        applyEmotionFeedback(nowMs(), { happy: -18 * q, angry: 0, sad: 30 * q });
        emitStateChange('cat-impact', { velocityChange: velocityChange });
    }

    // A bounded history of real body gestures, separate from needs, emotions
    // and autonomous scheduling. Only the renderer can confirm actual playback.
    function createCat1HissTrigger(): RuntimeState['hiss'] {
        var inputLimit = 6;
        var windowMs = 5000;
        var cooldownMs = 90000;
        var inputs: number[] = [];
        var cooldownUntil = 0;
        function record(at: number, bodyInput: boolean, provocation: boolean) {
            if (!runtimeState.active || runtimeState.tier !== TIERS.CAT1 ||
                at < runtimeState.enteredAt || at < cooldownUntil) return false;
            if (bodyInput) {
                inputs.push(at);
                if (inputs.length > inputLimit) inputs.shift();
                if (inputs.length === inputLimit && at - inputs[0] <= windowMs) return true;
            }
            // Sample before this gesture applies its own anger increase.
            var model = runtimeState.emotions;
            return provocation && model.appearance(model.read(at)).name === 'angry';
        }
        return {
            record: record,
            clearInputs: function () { inputs.length = 0; },
            started: function () {
                inputs.length = 0;
                cooldownUntil = nowMs() + cooldownMs;
            },
        };
    }

    function requestCat1Hiss() {
        dispatchRuntimeEvent('neko:cat-mind:hiss', { tier: TIERS.CAT1 });
    }

    function recordYarnInteraction(interrupted: boolean, timestamp?: number) {
        if (!runtimeState.active) return;
        if (!Number.isFinite(timestamp)) timestamp = nowMs();
        if (timestamp! < runtimeState.enteredAt) return;
        var hiss = interrupted && runtimeState.hiss.record(timestamp!, false, true);
        applyEmotionFeedback(timestamp!, interrupted ? EMOTION_FEEDBACK.tiredOrInterrupted : EMOTION_FEEDBACK.offer);
        if (hiss) requestCat1Hiss();
    }

    function adjustMind(delta: Partial<MindFields>) {
        (Object.keys(delta) as Array<keyof MindFields>).forEach(function (field) {
            if (MIND_FIELDS.indexOf(field) === -1 || !Number.isFinite(delta[field])) return;
            runtimeState.fields[field] = Math.max(0, Math.min(100, runtimeState.fields[field] + delta[field]!));
        });
    }

    function remainingNeed(points: number) {
        var level = points / 100;
        return (1 - level) * (1 + 0.8 * level);
    }

    function mergeInteractionNeed(evidence: InteractionDose, tier = runtimeState.tier) {
        // Physical work is billed separately, once per real path or playback.
        var awake = tier === TIERS.CAT1;
        var dose = awake ? evidence.awake : evidence.resting;
        var cost = awake ? evidence.awakeCost : evidence.restingCost;
        if (awake && (evidence === INTERACTION_FEEDBACK_POLICY.dragEnd ||
            evidence === INTERACTION_FEEDBACK_POLICY.rapidTerminal)) {
            // Weaker response to dragging as the cat tires. The path has already been paid.
            var minimum = 0.2579;
            dose *= minimum + (1 - minimum) * clamp01(runtimeState.fields.energy / 60);
        } else if (awake && evidence === INTERACTION_FEEDBACK_POLICY.localText) {
            // Keep the usual response until fatigue is severe. Below 25, taper
            // continuously from the existing multiplier at 25 to 40% at zero.
            // Use energy at message arrival without advancing the scheduler's shared tick.
            var energy = Math.max(0, runtimeState.fields.energy + cat1EnergyDeltaAt(runtimeState.updatedAt));
            dose *= energy < 25
                ? 0.4 + (1.63 - 0.4) * energy / 25
                : 1 + 0.018 * Math.max(0, 60 - energy);
        }
        adjustMind({
            interaction_need: 100 * dose * remainingNeed(runtimeState.fields.interaction_need),
            energy: -(cost || 0)
        });
    }

    function isStaleInteractionGesture(observation: Observation) {
        var type = observation.type;
        if (type !== OBSERVATION_TYPES.DRAG_START && type !== OBSERVATION_TYPES.RAPID_DRAG &&
            type !== OBSERVATION_TYPES.DRAG_END && type !== OBSERVATION_TYPES.DRAG_CANCELLED) return false;
        var id = getInteractionActivityId(observation.detail);
        if (!id) return false;
        if (hasAccountedInteractionActivity(id)) return true;
        var current = runtimeState.interactionGesture;
        if (!current || current.activityId === id) return false;
        // Only a newer start may replace an unfinished identified gesture.
        if (type === OBSERVATION_TYPES.DRAG_START) return observation.timestamp < current.startedAt;
        return !!current.activityId;
    }

    function beginInteractionGesture(observation: Observation) {
        var observationAt = Number(observation && observation.timestamp) || nowMs();
        var current = runtimeState.interactionGesture;
        var activityId = getInteractionActivityId(observation.detail);
        if (current) {
            var replaced = observation.type === OBSERVATION_TYPES.DRAG_START && activityId && activityId !== current.activityId;
            var expired = !current.activityId && observationAt - current.startedAt > 10 * 1000;
            if (!replaced && !expired) return current;
            rememberAccountedInteractionActivity(current.activityId);
        }
        runtimeState.interactionGesture = {
            startedAt: observationAt,
            activityId: activityId,
            movementConfirmed: false,
            interruptedYarn: false,
            tier: observation.tier,
            rapidApplied: false,
        };
        return runtimeState.interactionGesture;
    }

    // Pointer-down is pending. Active, rapid and measured terminal facts
    // can all confirm the same movement, but only the first earns the dose.
    function confirmInteractionMovement(gesture: InteractionGesture | null) {
        if (!gesture || gesture.movementConfirmed) return;
        gesture.movementConfirmed = true;
        mergeInteractionNeed(INTERACTION_FEEDBACK_POLICY.dragStart, gesture.tier);
    }

    function applyRapidGestureFeedback(observation: Observation) {
        var gesture = beginInteractionGesture(observation);
        if (!gesture || gesture.rapidApplied) return;
        confirmInteractionMovement(gesture);
        gesture.rapidApplied = true;
        mergeInteractionNeed(INTERACTION_FEEDBACK_POLICY.rapidImmediate, gesture.tier);
    }

    function getInteractionActivityId(detail: Report) {
        return detail && typeof detail.activityId === 'string' ? detail.activityId : '';
    }

    function hasAccountedInteractionActivity(activityId: string) {
        return !!activityId && runtimeState.accountedInteractionActivityIds.indexOf(activityId) !== -1;
    }

    function rememberAccountedInteractionActivity(activityId: string) {
        if (!activityId || hasAccountedInteractionActivity(activityId)) return;
        runtimeState.accountedInteractionActivityIds.push(activityId);
        if (runtimeState.accountedInteractionActivityIds.length > ACCOUNTED_INTERACTION_ACTIVITY_LIMIT) {
            runtimeState.accountedInteractionActivityIds.splice(
                0,
                runtimeState.accountedInteractionActivityIds.length - ACCOUNTED_INTERACTION_ACTIVITY_LIMIT
            );
        }
    }

    function settleInteractionGesture(cancelled: boolean, observation: Observation) {
        var detail = observation && observation.detail;
        var activityId = getInteractionActivityId(detail);
        var gesture = runtimeState.interactionGesture;
        var observationAt = observation.timestamp;
        if (gesture && !gesture.activityId && observationAt - Number(gesture.startedAt || 0) > 10 * 1000) {
            gesture = null;
        }
        runtimeState.interactionGesture = null;
        // A stable terminal id is sufficient evidence for end-only platforms.
        // An unidentified orphan terminal is not safe to count as interaction.
        if (!gesture && !activityId) return false;
        rememberAccountedInteractionActivity(activityId || gesture!.activityId);
        // Demotion and release listeners can run in either order.
        var tier = gesture ? gesture.tier : observation.tier;
        var moved = applyPhysicalActivity(detail, tier, gesture?.entryEnergyExcess);
        if (!moved && (cancelled || detail.pathDistancePx === 0)) return false;
        confirmInteractionMovement(gesture);
        var rapid = gesture && gesture.rapidApplied && gesture.tier === TIERS.CAT1;
        var hiss = moved && tier === TIERS.CAT1 &&
            runtimeState.hiss.record(observationAt, true, !!(rapid || gesture?.interruptedYarn));
        if (moved && gesture) {
            // Include CAT1 drain accrued since the last clock or rest sync, so
            // the tired threshold does not depend on tick or listener order.
            var energyAtRelease = runtimeState.fields.energy +
                (rapid && runtimeState.tier === TIERS.CAT1 ? cat1EnergyDeltaAt(observationAt) : 0);
            if (gesture.interruptedYarn || (rapid && energyAtRelease <= 20)) {
                applyEmotionFeedback(observationAt, EMOTION_FEEDBACK.tiredOrInterrupted);
            } else if (rapid) applyEmotionFeedback(observationAt, EMOTION_FEEDBACK.rapid);
        }
        if (hiss) requestCat1Hiss();
        mergeInteractionNeed(gesture && gesture.rapidApplied
            ? INTERACTION_FEEDBACK_POLICY.rapidTerminal
            : cancelled ? INTERACTION_FEEDBACK_POLICY.dragCancelled : INTERACTION_FEEDBACK_POLICY.dragEnd, tier);
        return true;
    }

    function hasAccountedPhysicalActivity(activityId: string) {
        return !!activityId && runtimeState.accountedPhysicalActivityIds.indexOf(activityId) !== -1;
    }

    function rememberAccountedPhysicalActivity(activityId: string) {
        if (!activityId || hasAccountedPhysicalActivity(activityId)) return;
        runtimeState.accountedPhysicalActivityIds.push(activityId);
        if (runtimeState.accountedPhysicalActivityIds.length > ACCOUNTED_PHYSICAL_ACTIVITY_LIMIT) {
            runtimeState.accountedPhysicalActivityIds.splice(
                0,
                runtimeState.accountedPhysicalActivityIds.length - ACCOUNTED_PHYSICAL_ACTIVITY_LIMIT
            );
        }
    }

    function applyPhysicalActivity(detail: Report, tier = runtimeState.tier, entryEnergyExcess = 0) {
        var activityId = getInteractionActivityId(detail);
        if (!activityId || hasAccountedPhysicalActivity(activityId)) return false;
        // A measured zero takes precedence over any displacement or plan.
        var distance = Number(detail.pathDistancePx ?? detail.movedDistancePx ?? detail.distancePx ?? detail.displacementPx);
        if (!Number.isFinite(distance) || distance <= 0) return false;
        rememberAccountedPhysicalActivity(activityId);
        var duration = Number(detail.durationMs ?? detail.plannedDurationMs);
        var travel = clamp01(distance / 160);
        var effort = Number.isFinite(duration) && duration > 0 ? Math.min(travel, duration / 2200) : travel;
        var cost = smoothstep01(0.8 * travel + 0.2 * effort);
        var awake = tier === TIERS.CAT1;
        adjustMind({
            satiety: -(awake ? 4 : 3.9) * cost,
            energy: -Math.max(0, (awake ? 4.7214 : 2.09) * cost - entryEnergyExcess)
        });
        return true;
    }

    function applyPlaybackCost(detail: Report, completed: boolean, stretch: boolean) {
        var id = detail.activityId || detail.runId || detail.requestId;
        if (id && hasAccountedPhysicalActivity(id)) return;
        var progress = completed ? 1 : clamp01(detail.playbackProgress);
        if (id) rememberAccountedPhysicalActivity(id);
        var awake = runtimeState.tier === TIERS.CAT1;
        var energyCost = stretch ? (awake ? 1.8053 : 0.5)
            : (awake ? 8.7007 : 6.5);
        adjustMind({ satiety: stretch ? 0 : -5.9609 * progress, energy: -energyCost * progress });
    }

    // Independent stretch and desktop walks have no selector result. Settle
    // their physical work without waking the selector or creating an episode.
    function settleBodyActivity(detail: Report & { startedAt: number; kind: string }) {
        if (!runtimeState.active || !detail || !detail.activityId ||
            detail.startedAt < runtimeState.enteredAt) return;
        if (detail.kind === 'stretch') {
            applyPlaybackCost(detail, detail.completed === true, true);
        } else if (detail.kind === 'walk') {
            applyPhysicalActivity(detail);
        }
    }

    function isResting() {
        var providers = window.NekoCatMindActionProviders;
        return !!(providers && typeof providers.isResting === 'function' && providers.isResting(runtimeState.tier));
    }

    // CAT1 resting recovery offsets the usual drain only below 12 energy.
    // Integrate the same rate across delayed ticks and split rest intervals.
    function cat1RestDelta(energy: number, minutes: number, rate: TierNeeds) {
        var threshold = 12;
        var steadyMinutes = Math.min(minutes, Math.max(0, energy - threshold) / rate.energy);
        var spent = steadyMinutes * rate.energy;
        var slope = 1.5 / threshold;
        var balance = threshold - rate.energy / slope;
        return -spent + (energy - spent - balance) * Math.expm1(-slope * (minutes - steadyMinutes));
    }

    function cat1EnergyDeltaAt(timestamp: number) {
        var clock = runtimeState.clock;
        var minutes = Math.max(0, timestamp - clock.restCheckedAt) / 60000;
        var rate = TIER_NEEDS[TIERS.CAT1];
        return clock.resting
            ? cat1RestDelta(runtimeState.fields.energy, minutes, rate)
            : -(rate.energy + rate.rest) * minutes;
    }

    // Rest boundaries never generate observations or move the autonomous tick.
    function syncRest(timestamp: number, flush: boolean) {
        if (!runtimeState.active) return;
        var clock = runtimeState.clock;
        var resting = isResting();
        if (!flush && resting === clock.resting) return;
        var at = Math.max(clock.restCheckedAt, timestamp);
        var rate = TIER_NEEDS[runtimeState.tier];
        if (runtimeState.tier === TIERS.CAT1) {
            adjustMind({ energy: cat1EnergyDeltaAt(at) });
        } else if (clock.resting && rate) {
            adjustMind({ energy: rate.rest * ((at - clock.restCheckedAt) / 60000) });
        }
        clock.restCheckedAt = at;
        clock.resting = resting;
    }

    function advanceNeeds(elapsedMs: number) {
        var rate = TIER_NEEDS[runtimeState.tier];
        if (!rate || elapsedMs <= 0) return;
        var minutes = elapsedMs / 60000;
        var fields = runtimeState.fields;
        var current = fields.interaction_need;
        var value = current + rate.interaction * minutes;
        if (value > rate.comfort) {
            value = rate.comfort + (value - rate.comfort) * Math.pow(0.5, minutes / rate.halfLifeMinutes);
        }
        adjustMind({
            satiety: -rate.satiety * minutes,
            energy: runtimeState.tier === TIERS.CAT1 ? 0 : -(rate.energy + rate.rest) * minutes,
            interaction_need: value - current
        });
    }

    function applyElapsedMindTime(observation: Observation) {
        if (observation.source !== 'cat-mind-clock') return;
        var elapsedMs = Number(observation.detail.elapsedMs);
        if (!Number.isFinite(elapsedMs) || elapsedMs <= 0) return;
        var clock = runtimeState.clock;
        // The preceding tier may already have settled part of this tick.
        advanceNeeds(Math.min(elapsedMs, observation.timestamp - clock.needsAt));
        clock.needsAt = Math.max(clock.needsAt, observation.timestamp);
        syncRest(observation.timestamp, true);
    }

    function reduceObservation(observation: Observation) {
        var type = observation.type;
        if (type === OBSERVATION_TYPES.CAT_ELAPSED) {
            applyElapsedMindTime(observation);
            return;
        }
        if (type === OBSERVATION_TYPES.TIER_CHANGED) {
            var nextTier = normalizeTier(observation.tier || observation.detail.tier);
            if (nextTier !== runtimeState.tier) {
                clearInteractionFeedback(observation.timestamp);
                var clock = runtimeState.clock;
                advanceNeeds(observation.timestamp - clock.needsAt);
                clock.needsAt = Math.max(clock.needsAt, observation.timestamp);
                syncRest(observation.timestamp, true);
                var fields = runtimeState.fields;
                if (nextTier === TIERS.CAT2 || nextTier === TIERS.CAT3) {
                    var cap = nextTier === TIERS.CAT2 ? 57.65 : 40.6;
                    var gesture = runtimeState.interactionGesture;
                    if (nextTier === TIERS.CAT2 && runtimeState.tier === TIERS.CAT3 && gesture?.tier === TIERS.CAT3) {
                        // If demotion arrived first, the cap already absorbed this much of the pending drag cost.
                        gesture.entryEnergyExcess = Math.max(0, fields.energy - cap);
                    }
                    fields.energy = Math.min(fields.energy, cap);
                }
                runtimeState.tier = nextTier;
                clock.resting = isResting();
            }
            return;
        }
        if (type === OBSERVATION_TYPES.DRAG_START) {
            beginInteractionGesture(observation);
        } else if (type === OBSERVATION_TYPES.DRAG_END || type === OBSERVATION_TYPES.DRAG_CANCELLED) {
            var cancelled = type === OBSERVATION_TYPES.DRAG_CANCELLED;
            if (settleInteractionGesture(cancelled, observation)) recordCatInteraction(observation.timestamp);
        } else if (type === OBSERVATION_TYPES.RAPID_DRAG) {
            applyRapidGestureFeedback(observation);
        } else if (type === OBSERVATION_TYPES.CAT_HOVER_REACTION) {
            if (!runtimeState.lastHoverScheduledAt ||
                observation.timestamp - runtimeState.lastHoverScheduledAt >= HOVER_DEDUPE_WINDOW_MS) {
                mergeInteractionNeed(INTERACTION_FEEDBACK_POLICY.hover);
                applyEmotionFeedback(observation.timestamp, EMOTION_FEEDBACK.hover);
            }
        } else if (type === OBSERVATION_TYPES.CAT_LOCAL_TEXT_RECEIVED) {
            recordCatInteraction(observation.timestamp);
            mergeInteractionNeed(INTERACTION_FEEDBACK_POLICY.localText);
            applyEmotionFeedback(observation.timestamp, EMOTION_FEEDBACK.reassure);
        } else if (type === OBSERVATION_TYPES.THOUGHT_BUBBLE_POP) {
            recordCatInteraction(observation.timestamp);
            var awake = runtimeState.tier === TIERS.CAT1;
            adjustMind({
                interaction_need: -(awake ? 0.28 : 0.213) * runtimeState.fields.interaction_need
            });
            applyEmotionFeedback(observation.timestamp, EMOTION_FEEDBACK.reassure);
        } else if (type === OBSERVATION_TYPES.CHAT_YARN_DRAG_COMPLETED) {
            var detail = observation.detail;
            if (detail.interruptedYarn === true && detail.userInitiated && detail.pathDistancePx! > 0) {
                recordYarnInteraction(true, observation.timestamp);
            } else if (detail.playable === true && getYarnOfferIntentStrength(observation)) {
                recordYarnInteraction(false, observation.timestamp);
            }
        } else if (type === OBSERVATION_TYPES.CHAT_MINIMIZED_VISIBLE ||
            type === OBSERVATION_TYPES.CHAT_MINIMIZED_MOVED_FAR ||
            type === OBSERVATION_TYPES.CHAT_COMPACT_SURFACE_VISIBLE ||
            type === OBSERVATION_TYPES.CHAT_IDLE_DOCKED_NEAR_CAT ||
            type === OBSERVATION_TYPES.CHAT_EXPANDED) {
            // Window geometry is an execution/provider fact, not a user need.
            // It still enters recent events and schedules the next decision.
            return;
        } else if (type === OBSERVATION_TYPES.CAT1_WALK_DONE_NEAR_CHAT) {
            // A cancelled journey still settles the distance already walked,
            // but must not receive the semantic reward for reaching chat.
            if (!(observation.detail &&
                (observation.detail.completed === false || observation.detail.cancelled === true))) {
                adjustMind({ interaction_need: 5, energy: -1.45706454 });
            }
            applyPhysicalActivity(observation.detail);
        } else if (type === OBSERVATION_TYPES.CAT1_STRETCH_DONE_NEAR_CHAT) {
            applyPlaybackCost(observation.detail, true, true);
            adjustMind({ interaction_need: -1.6484 });
        } else if (type === OBSERVATION_TYPES.CAT1_COMPACT_TOP_EDGE_DONE) {
            adjustMind({ interaction_need: 4, energy: -4.14113081 });
            applyPhysicalActivity(observation.detail);
        } else if (type === OBSERVATION_TYPES.CAT1_COMPACT_TOP_EDGE_DROP ||
            type === OBSERVATION_TYPES.EDGE_PEEK_AFTER_DRAG) {
            adjustMind({ interaction_need: 4, energy: -2 });
        } else if (type === OBSERVATION_TYPES.SOCIAL_PING_DONE) {
            // In a busy exchange a single reply settles less of the shared need.
            var fields = runtimeState.fields;
            var surplus = Math.max(0, fields.interaction_need - 39);
            var relief = Math.max(29.0526 * 0.35, 29.0526 - 1.4228 * surplus * clamp01((fields.energy - 64) / 12));
            adjustMind({ interaction_need: -relief, energy: -0.6042 });
        } else if (type === OBSERVATION_TYPES.SMALL_MOVE_DONE ||
            type === OBSERVATION_TYPES.SMALL_MOVE_CANCELLED) {
            applyPhysicalActivity(observation.detail);
            if (type === OBSERVATION_TYPES.SMALL_MOVE_DONE) {
                adjustMind({ energy: -0.2668, interaction_need: -4.9407 });
            }
        } else if (type === OBSERVATION_TYPES.EAT_DONE) {
            adjustMind({ satiety: 33.6594, energy: 12.1117, interaction_need: 0.0885 });
            applyEmotionFeedback(observation.timestamp, EMOTION_FEEDBACK.eat);
        } else if (type === OBSERVATION_TYPES.PLAY_DONE ||
            type === OBSERVATION_TYPES.CAT1_LOCAL_PLAY_DONE) {
            applyPlaybackCost(observation.detail, true, false);
            var playRelief = Math.min(28.3359, Math.max(18, runtimeState.fields.interaction_need - 24.3918));
            adjustMind({ interaction_need: -playRelief });
            applyEmotionFeedback(observation.timestamp, EMOTION_FEEDBACK.play);
        } else if (type === OBSERVATION_TYPES.PLAY_CANCELLED ||
            type === OBSERVATION_TYPES.CAT1_LOCAL_PLAY_CANCELLED) {
            applyPlaybackCost(observation.detail, false, false);
        } else if (type === OBSERVATION_TYPES.SLEEP_FEEDBACK_DONE) {
            // Apply recovery only on a confirmed sleep feedback, up to the
            // fitted ceiling for the current satiety and interaction need.
            var needs = runtimeState.fields;
            var deep = observation.tier === TIERS.CAT3;
            // A full stomach must not cap deep sleep recovery indefinitely.
            // The remaining deficit falls to zero as energy recovers.
            var deficit = deep ?
                Math.min(3.7 - 0.95 * (72.5 - needs.satiety), 3.7, Math.max(0, 94.25 - needs.energy)) :
                5.1 - 0.055 * (67 - needs.satiety) + 0.025 * (needs.interaction_need - 43);
            var recovery = Math.min(deep ? 25.3 : 20.02, 100 - needs.energy - Math.max(0, deficit));
            adjustMind({ satiety: -2, energy: Math.max(0, recovery), interaction_need: 4 / 3 });
        }
    }

    function addRecentEvent(observation: Observation) {
        if (isClockObservationType(observation.type) ||
            observation.type === OBSERVATION_TYPES.GLOBAL_USER_ACTIVITY) return;
        runtimeState.sequence += 1;
        runtimeState.recentEvents.push(Object.freeze({
            seq: runtimeState.sequence,
            type: observation.type,
            category: categorizeObservation(observation.type),
            source: observation.source,
            tier: observation.tier,
            timestamp: observation.timestamp,
            detail: clonePlain(observation.detail) || {},
        }));
        if (runtimeState.recentEvents.length > RECENT_EVENT_LIMIT) {
            runtimeState.recentEvents.splice(0, runtimeState.recentEvents.length - RECENT_EVENT_LIMIT);
        }
    }

    function observe(payload: Report) {
        var observation = normalizeObservationPayload(payload);
        if (!observation) {
            return null;
        }
        if (!runtimeState.active && observation.type !== OBSERVATION_TYPES.CAT_ENTERED) {
            return null;
        }
        // A delayed renderer terminal cannot establish a new activity after re-entry.
        if (observation.timestamp < runtimeState.enteredAt && (
            observation.type === OBSERVATION_TYPES.CHAT_YARN_DRAG_COMPLETED ||
            observation.type === OBSERVATION_TYPES.DRAG_START ||
            observation.type === OBSERVATION_TYPES.RAPID_DRAG ||
            observation.type === OBSERVATION_TYPES.DRAG_END ||
            observation.type === OBSERVATION_TYPES.DRAG_CANCELLED ||
            isPlayTerminal(observation.type))) return null;
        if (isStaleInteractionGesture(observation) || rememberObservationKey(observation)) {
            return null;
        }

        runtimeState.updatedAt = observation.timestamp;
        reduceObservation(observation);
        applyActionIntentObservation(observation);
        if (isUserInteractionObservationType(observation.type)) {
            recordReturnEpisodeInteraction();
        }
        if (recordsUserActivity(observation.type)) {
            var previousInteractionAt = Number(runtimeState.clock.lastUserInteractionAt) || 0;
            if (observation.timestamp > previousInteractionAt) {
                runtimeState.clock.lastUserInteractionAt = observation.timestamp;
            }
        }
        addRecentEvent(observation);
        if (shouldScheduleDecisionForObservation(observation)) {
            // Use the same short coalescing window for hover counts and wakeups.
            if (observation.type === OBSERVATION_TYPES.CAT_HOVER_REACTION) {
                recordCatInteraction(observation.timestamp);
            }
            scheduleDecision(observation);
        }
        emitStateChange('observation', { observation: observation });
        return clonePlain(observation);
    }

    function buildReturnSummaryDraft(): ReturnSummary {
        var summary: ReturnSummary = {
            duration_seconds: currentDurationSeconds(),
            entry: runtimeState.entry || 'manual',
            final_tier: runtimeState.tier,
        };
        var episode = buildReturnEpisode();
        if (episode) summary.episode = episode;
        return summary;
    }

    function beginCatMind(detail: Report) {
        var eventDetail = detail && typeof detail === 'object' ? detail : {};
        var timestamp = Number(eventDetail.timestamp);
        if (!Number.isFinite(timestamp)) {
            timestamp = nowMs();
        }
        if (runtimeState.active) {
            return getState();
        }
        clearActionRequestLeaseTimer();
        runtimeState = createInitialRuntimeState();
        runtimeState.active = true;
        var isStartupDefaultCat = eventDetail.startupDefaultForm === 'cat';
        runtimeState.entry = eventDetail.autoGoodbye === true ||
            eventDetail.source === 'auto-goodbye' || isStartupDefaultCat
            ? 'auto'
            : 'manual';
        runtimeState.fields = createInitialMindFields(runtimeState.entry);
        runtimeState.tier = TIERS.CAT1;
        runtimeState.enteredAt = timestamp;
        runtimeState.updatedAt = timestamp;
        clearInteractionFeedback(timestamp);
        var lastInteractionAt = Number(eventDetail.lastInteractionAt);
        if ((!Number.isFinite(lastInteractionAt) || lastInteractionAt <= 0) &&
            runtimeState.entry === 'auto') {
            try {
                var autoGoodbyeState = window.nekoAutoGoodbye &&
                    typeof window.nekoAutoGoodbye.getState === 'function'
                    ? window.nekoAutoGoodbye.getState()
                    : null;
                lastInteractionAt = Number(autoGoodbyeState && autoGoodbyeState.lastInteractionAt);
            } catch (_) {}
        }
        startAutonomousClock(timestamp, lastInteractionAt);
        observe({
            type: OBSERVATION_TYPES.CAT_ENTERED,
            source: isStartupDefaultCat
                ? 'startup-default-form'
                : (runtimeState.entry === 'auto' ? 'auto-goodbye' : 'manual-goodbye'),
            tier: TIERS.CAT1,
            timestamp: timestamp,
            detail: {
                entry: runtimeState.entry,
                reason: eventDetail.reason || (isStartupDefaultCat
                    ? 'startup-default-cat'
                    : (runtimeState.entry === 'auto' ? 'idle-timeout' : 'manual-goodbye')),
                autoGoodbye: eventDetail.autoGoodbye === true,
                startupDefaultForm: isStartupDefaultCat ? 'cat' : undefined,
            },
        });
    }

    function isCatGreetingReturnSource(source: string) {
        return source === 'live2d-return-click' ||
            source === 'vrm-return-click' ||
            source === 'mmd-return-click' ||
            source === 'pngtuber-return-click';
    }

    function finishCatMindReturn(source: string) {
        if (!runtimeState.active) {
            return;
        }
        var returnSource = source || 'return-click';
        observe({
            type: OBSERVATION_TYPES.RETURN_CLICK,
            source: returnSource,
            tier: runtimeState.tier,
            timestamp: nowMs(),
            detail: {
                reason: returnSource,
            },
        });
        var summary = Object.freeze(buildReturnSummaryDraft());
        clearAutonomousClock();
        clearActionRequestLeaseTimer();
        runtimeState = createInitialRuntimeState();
        if (isCatGreetingReturnSource(returnSource)) {
            runtimeState.returnSummaryDraft = summary;
        }
        runtimeState.lastResetReason = 'return';
        clearInteractionFeedback(nowMs());
        runtimeState.updatedAt = nowMs();
        emitStateChange('return', { source: returnSource });
        dispatchRuntimeEvent(EVENT_NAMES.RETURN_SUMMARY, {
            source: returnSource,
            timestamp: runtimeState.updatedAt,
            summary: clonePlain(summary),
        });
    }

    function syncCatAppearanceLifecycle(detail: Report) {
        var eventDetail = detail && typeof detail === 'object' ? detail : {};
        if (eventDetail.active === true) {
            beginCatMind(eventDetail);
            var activeTier = normalizeTier(eventDetail.tier);
            if (activeTier !== 'none' && activeTier !== runtimeState.tier) {
                observeTierChange({
                    type: 'visual-tier',
                    tier: activeTier,
                    source: eventDetail.source || 'cat-appearance',
                    reason: eventDetail.reason || 'cat-appearance-active',
                    timestamp: eventDetail.timestamp,
                });
            }
            return getState();
        }
        if (eventDetail.active !== false) {
            return getState();
        }
        if (eventDetail.returnCommitted === true) {
            return finishCatMindReturn(eventDetail.returnSource || eventDetail.source || 'return-click');
        }
        if (runtimeState.active || (eventDetail.discardReturnSummary === true && runtimeState.returnSummaryDraft)) {
            return resetRuntime(eventDetail.reason || 'cat-appearance-ended');
        }
        return getState();
    }

    function observeTierChange(detail: Report) {
        if (!detail || typeof detail !== 'object' || detail.type !== 'visual-tier') {
            return;
        }
        var tier = normalizeTier(detail.tier);
        observe({
            type: OBSERVATION_TYPES.TIER_CHANGED,
            source: detail.source || 'auto-goodbye',
            tier: tier,
            timestamp: detail.timestamp,
            detail: {
                reason: detail.reason || '',
                sourceType: detail.type,
            },
        });
        if (detail.source === 'return-ball-drag-demotion') {
            observe({
                type: OBSERVATION_TYPES.TIER_DEMOTED_BY_DRAG,
                source: detail.source,
                tier: tier,
                timestamp: detail.timestamp,
                detail: {
                    reason: detail.reason || 'return-ball-drag-end',
                },
            });
        }
    }

    function observeGlobalUserActivity(detail: Report) {
        if (!detail || typeof detail !== 'object' || detail.type !== 'user-interaction') {
            return;
        }
        observe({
            type: OBSERVATION_TYPES.GLOBAL_USER_ACTIVITY,
            source: detail.source || 'auto-goodbye',
            tier: runtimeState.tier,
            timestamp: detail.timestamp,
            detail: {
                preserveVisualTierCountdown: detail.preserveVisualTierCountdown === true,
            },
        });
    }

    function observeReturnBallManualMove(detail: Report) {
        if (!detail || typeof detail !== 'object') {
            return;
        }
        var reason = typeof detail.reason === 'string' ? detail.reason : '';
        var type = '';
        if (reason === 'return-ball-drag-start') {
            type = OBSERVATION_TYPES.DRAG_START;
        } else if (reason === 'return-ball-drag-active') {
            var gesture = runtimeState.interactionGesture;
            if (gesture && (!gesture.activityId || gesture.activityId === detail.activityId)) {
                confirmInteractionMovement(gesture);
                if (detail.interruptedYarn === true) gesture.interruptedYarn = true;
            }
            return;
        } else if (reason === 'return-ball-drag-cancel') {
            type = OBSERVATION_TYPES.DRAG_CANCELLED;
        } else if (reason === 'return-ball-drag-end') {
            type = detail.dragCancelled === true
                ? OBSERVATION_TYPES.DRAG_CANCELLED
                : OBSERVATION_TYPES.DRAG_END;
        } else if (reason === 'return-ball-drag-motion' && detail.rapidDrag === true) {
            type = OBSERVATION_TYPES.RAPID_DRAG;
        }
        if (!type) {
            return;
        }
        observe({
            type: type,
            source: 'return-ball',
            tier: detail.tier || runtimeState.tier,
            timestamp: detail.timestamp,
            detail: detail,
        });
    }

    function observeThoughtBubblePop(detail: Report) {
        observe({
            type: OBSERVATION_TYPES.THOUGHT_BUBBLE_POP,
            source: detail && detail.source ? detail.source : 'thought-bubble',
            tier: detail && detail.tier ? detail.tier : runtimeState.tier,
            timestamp: detail && detail.timestamp,
            detail: detail || {},
        });
    }

    function acceptDesktopChatLifecycleUpdate(detail: Report) {
        var sourceUpdatedAt = Number(detail.timestamp);
        if (!Number.isFinite(sourceUpdatedAt) || sourceUpdatedAt <= 0) {
            sourceUpdatedAt = nowMs();
        }
        var lifecycleSequence = Number(detail.lifecycleSequence);
        if (!Number.isSafeInteger(lifecycleSequence) || lifecycleSequence <= 0) {
            lifecycleSequence = 0;
        }
        var lifecycleTerminal = detail.available === false;
        if (latestDesktopChatMinimizedSourceAt > 0 &&
            sourceUpdatedAt < latestDesktopChatMinimizedSourceAt) {
            return;
        }
        var sameTimestamp = latestDesktopChatMinimizedSourceAt > 0 &&
            sourceUpdatedAt === latestDesktopChatMinimizedSourceAt;
        if (sameTimestamp && lifecycleSequence > 0 && latestDesktopChatLifecycleSequence > 0) {
            if (lifecycleSequence < latestDesktopChatLifecycleSequence) return;
            if (lifecycleSequence === latestDesktopChatLifecycleSequence &&
                latestDesktopChatLifecycleTerminal && !lifecycleTerminal) {
                return;
            }
        } else if (sameTimestamp && latestDesktopChatLifecycleTerminal && !lifecycleTerminal) {
            // Compatibility with native/older producers that do not yet carry
            // lifecycleSequence: an equal-time positive cannot overtake a terminal.
            return;
        }
        if (!sameTimestamp) {
            latestDesktopChatMinimizedSourceAt = sourceUpdatedAt;
            latestDesktopChatLifecycleSequence = lifecycleSequence;
        } else if (lifecycleSequence > 0 &&
            (latestDesktopChatLifecycleSequence <= 0 || lifecycleSequence >= latestDesktopChatLifecycleSequence)) {
            latestDesktopChatLifecycleSequence = lifecycleSequence;
        }
        latestDesktopChatLifecycleTerminal = lifecycleTerminal;
        return true;
    }

    function retireDesktopChatMinimizedLifecycle() {
        runtimeState.lastChatMinimizedRect = null;
        runtimeState.lastChatMinimizedState = null;
        runtimeState.lastChatIdleDocked = false;
    }

    function observeDesktopChatMinimized(detail: Report) {
        if (!detail || typeof detail !== 'object') {
            return;
        }
        if (!acceptDesktopChatLifecycleUpdate(detail)) {
            return;
        }
        if (detail.available === false) {
            // 用户关闭/窗口隐藏是「目标不存在」，不是一次聊天框展开体验。
            retireDesktopChatMinimizedLifecycle();
            runtimeState.lastCompactSurfaceSignature = '';
            return;
        }
        var rect = normalizeRect(detail.screenRect);
        if (detail.reason === 'idle-dock-enter') {
            if (runtimeState.lastChatIdleDocked &&
                runtimeState.lastChatMinimizedState === true &&
                areRectsEqual(runtimeState.lastChatMinimizedRect, rect)) {
                return;
            }
            runtimeState.lastChatMinimizedRect = rect || runtimeState.lastChatMinimizedRect;
            runtimeState.lastChatMinimizedState = true;
            runtimeState.lastChatIdleDocked = true;
            observe({
                type: OBSERVATION_TYPES.CHAT_IDLE_DOCKED_NEAR_CAT,
                source: detail.source || 'chat-window',
                tier: runtimeState.tier,
                timestamp: detail.timestamp,
                detail: detail,
            });
            return;
        }
        if (detail.reason === 'idle-dock-exit') {
            // An already-minimized chat can leave dock without changing its
            // rect. Keep the state/rect deduplication, but allow a later dock
            // entry at that same rect to become a new observation.
            runtimeState.lastChatIdleDocked = false;
        }
        if (detail.minimized && rect) {
            var previousRect = runtimeState.lastChatMinimizedRect;
            // Native IPC, BroadcastChannel and local UI notifications can
            // report the same chat state with different reasons. A matching
            // minimized state and rect is one observation, not another
            // need feedback or selector opportunity.
            if (runtimeState.lastChatMinimizedState === true &&
                areRectsEqual(previousRect, rect)) {
                return;
            }
            var movedFar = !!previousRect &&
                rectCenterMoveDistance(previousRect, rect) >= CHAT_MOVED_FAR_DISTANCE_PX;
            runtimeState.lastChatMinimizedRect = rect;
            runtimeState.lastChatMinimizedState = true;
            runtimeState.lastChatIdleDocked = false;
            observe({
                type: movedFar ? OBSERVATION_TYPES.CHAT_MINIMIZED_MOVED_FAR : OBSERVATION_TYPES.CHAT_MINIMIZED_VISIBLE,
                source: detail.source || 'chat-window',
                tier: runtimeState.tier,
                timestamp: detail.timestamp,
                detail: detail,
            });
            return;
        }
        // The same applies to expanded notifications from any bridge.
        if (runtimeState.lastChatMinimizedState === false) {
            return;
        }
        runtimeState.lastChatMinimizedRect = null;
        runtimeState.lastChatMinimizedState = false;
        runtimeState.lastChatIdleDocked = false;
        observe({
            type: OBSERVATION_TYPES.CHAT_EXPANDED,
            source: detail.source || 'chat-window',
            tier: runtimeState.tier,
            timestamp: detail.timestamp,
            detail: detail,
        });
    }

    function observeCompactSurface(detail: Report) {
        if (!detail || typeof detail !== 'object') {
            // web 宿主关闭聊天框时清锚点会派发 detail=null；原地重开要能被重新观测。
            runtimeState.lastCompactSurfaceSignature = '';
            return;
        }
        if (detail.available === false) {
            observeDesktopChatMinimized(detail);
            return;
        }
        if (detail.heartbeat) {
            var heartbeatRestoresCompactLifecycle = detail.visible === true &&
                !!normalizeRect(detail.screenRect) &&
                (runtimeState.lastChatMinimizedState === false || latestDesktopChatLifecycleTerminal);
            if (heartbeatRestoresCompactLifecycle && acceptDesktopChatLifecycleUpdate(detail)) {
                // The first visible heartbeat may be the first delivered recovery.
                // Advance ordering without creating a repeated window observation.
                retireDesktopChatMinimizedLifecycle();
            }
            return;
        }
        if (!acceptDesktopChatLifecycleUpdate(detail)) {
            return;
        }
        var visible = detail.visible !== false;
        if (visible) {
            // A visible compact lifecycle supersedes the minimized surface
            // without inventing a chat-expanded observation. Inactive compact
            // tracking still advances the watermark but preserves its target.
            retireDesktopChatMinimizedLifecycle();
        }
        if (!visible && !detail.screenRect && !detail.left && !detail.width) {
            runtimeState.lastCompactSurfaceSignature = '';
            return;
        }
        // Electron 带 screenRect；单窗口 web 宿主的 layout 事件把几何直接平铺在 detail 上。
        var rect = normalizeRect(detail.screenRect) || normalizeRect(detail);
        var compactSignature = [
            visible ? 'visible' : 'hidden',
            rect ? [rect.left, rect.top, rect.width, rect.height].join(',') : '',
            // 拖拽 / 缩放在最后一个矩形上松手时只有这两个标志变化，松手要能重新唤起评估。
            detail.dragging === true ? 'dragging' : '',
            detail.resizeActive === true ? 'resizing' : '',
        ].join('|');
        if (compactSignature && compactSignature === runtimeState.lastCompactSurfaceSignature) {
            return;
        }
        runtimeState.lastCompactSurfaceSignature = compactSignature;
        observe({
            type: OBSERVATION_TYPES.CHAT_COMPACT_SURFACE_VISIBLE,
            source: detail.source || 'compact-surface',
            tier: runtimeState.tier,
            timestamp: detail.timestamp,
            detail: detail,
        });
    }

    function observeIdleReturnBallState(detail: Report) {
        if (!detail || typeof detail !== 'object') {
            return;
        }
        observe({
            type: OBSERVATION_TYPES.DESKTOP_OCCLUSION_OR_LAYER_CHANGE,
            source: detail.source || 'return-ball',
            tier: detail.tier || runtimeState.tier,
            timestamp: detail.timestamp,
            detail: detail,
        });
    }

    function observeChatSurfaceMode(detail: Report) {
        if (!detail || typeof detail !== 'object') {
            return;
        }
        var mode = typeof detail.mode === 'string' ? detail.mode : '';
        if (!mode) {
            return;
        }
        var type = mode === 'minimized'
            ? OBSERVATION_TYPES.CHAT_MINIMIZED_VISIBLE
            : (mode === 'compact' ? OBSERVATION_TYPES.CHAT_COMPACT_SURFACE_VISIBLE : OBSERVATION_TYPES.CHAT_EXPANDED);
        observe({
            type: type,
            source: 'react-chat-window',
            tier: runtimeState.tier,
            timestamp: detail.timestamp,
            detail: detail,
        });
    }

    function observeExternalObservation(detail: Report) {
        if (!detail || typeof detail !== 'object') {
            return;
        }
        observe({
            type: detail.type,
            source: detail.source || 'cat-idle-source',
            tier: detail.tier,
            timestamp: detail.timestamp,
            detail: detail.detail || {},
        });
    }

    function actionInterruptionObservationType(reason?: string) {
        var normalizedReason = typeof reason === 'string' ? reason : '';
        if (normalizedReason.indexOf('drag') !== -1) {
            return OBSERVATION_TYPES.ACTION_INTERRUPTED_BY_DRAG;
        }
        if (normalizedReason.indexOf('return') !== -1 ||
            normalizedReason.indexOf('cat-to-model') !== -1) {
            return OBSERVATION_TYPES.ACTION_INTERRUPTED_BY_RETURN;
        }
        if (normalizedReason.indexOf('tier') !== -1) {
            return OBSERVATION_TYPES.ACTION_INTERRUPTED_BY_TIER_CHANGE;
        }
        return '';
    }

    function actionResultObservationType(actionId: string, result: string) {
        if (actionId === ACTION_IDS.CAT1_SOCIAL_PING) {
            return result === 'done'
                ? OBSERVATION_TYPES.SOCIAL_PING_DONE
                : OBSERVATION_TYPES.SOCIAL_PING_FAILED;
        }
        if (actionId === ACTION_IDS.CAT1_EAT_SNACK) {
            return result === 'done'
                ? OBSERVATION_TYPES.EAT_DONE
                : OBSERVATION_TYPES.EAT_CANCELLED;
        }
        if (actionId === ACTION_IDS.CAT1_SMALL_MOVE) {
            return result === 'done'
                ? OBSERVATION_TYPES.SMALL_MOVE_DONE
                : OBSERVATION_TYPES.SMALL_MOVE_CANCELLED;
        }
        if (actionId === ACTION_IDS.CAT1_PLAY_YARN) {
            return result === 'done'
                ? OBSERVATION_TYPES.PLAY_DONE
                : OBSERVATION_TYPES.PLAY_CANCELLED;
        }
        if (actionId === ACTION_IDS.CAT1_IDLE_RANDOM) {
            return result === 'done'
                ? OBSERVATION_TYPES.CAT1_IDLE_RANDOM_DONE
                : OBSERVATION_TYPES.CAT1_IDLE_RANDOM_CANCELLED;
        }
        if (actionId === ACTION_IDS.CAT2_IDLE_RANDOM) {
            return result === 'done' ? OBSERVATION_TYPES.CAT2_IDLE_RANDOM_DONE : OBSERVATION_TYPES.CAT2_IDLE_RANDOM_CANCELLED;
        }
        if (actionId === ACTION_IDS.CAT3_IDLE_RANDOM) {
            return result === 'done' ? OBSERVATION_TYPES.CAT3_IDLE_RANDOM_DONE : OBSERVATION_TYPES.CAT3_IDLE_RANDOM_CANCELLED;
        }
        if (actionId === ACTION_IDS.CAT2_NAP_FEEDBACK ||
            actionId === ACTION_IDS.CAT3_SLEEP_FEEDBACK) {
            return result === 'done'
                ? OBSERVATION_TYPES.SLEEP_FEEDBACK_DONE
                : OBSERVATION_TYPES.SLEEP_FEEDBACK_FAILED;
        }
        return '';
    }

    function observeActionResult(detail: Report) {
        if (!detail || typeof detail !== 'object') {
            return;
        }
        var actionId = typeof detail.actionId === 'string' ? detail.actionId : '';
        var result = typeof detail.result === 'string' ? detail.result : '';
        var reason = typeof detail.reason === 'string' ? detail.reason : '';
        if (!actionId || !result) {
            return;
        }
        var lifecycle = settleActionLifecycleFromResult(detail);
        if (!lifecycle.settled) {
            runtimeState.scheduler.lastIgnoredActionResult = {
                actionId: actionId,
                requestId: detail && detail.detail && typeof detail.detail.requestId === 'string'
                    ? detail.detail.requestId
                    : '',
                result: result,
                timestamp: Number.isFinite(Number(detail.timestamp)) ? Number(detail.timestamp) : nowMs(),
                reason: 'unmatched_or_nonterminal_result',
            };
            emitStateChange('action-result-ignored', {
                actionId: actionId,
                requestId: detail && detail.detail && detail.detail.requestId,
            });
            return;
        }
        // A renderer may accept a request and then report a terminal result
        // without ever proving that playback started. Recover the lease, but
        // do not invent cooldown, completion feedback, or return-episode facts.
        if (!lifecycle.applyResult) {
            queueDeferredDecisionIfNeeded();
            return;
        }
        if (result === 'done') {
            recordReturnEpisodeActionDone(actionId);
        }
        var terminalType = actionResultObservationType(actionId, result);
        if (!terminalType) {
            return;
        }
        var actionDetail = clonePlain(detail.detail) || {};
        actionDetail.actionId = actionId;
        actionDetail.result = result;
        actionDetail.reason = reason;
        observe({
            type: terminalType,
            source: detail.source || 'cat-mind-runner',
            tier: detail.tier || runtimeState.tier,
            timestamp: detail.timestamp,
            detail: actionDetail,
        });
        var interruptedType = result === 'interrupted'
            ? actionInterruptionObservationType(reason)
            : '';
        if (interruptedType) {
            var interruptionTimestamp = Number(detail.timestamp);
            if (!Number.isFinite(interruptionTimestamp)) interruptionTimestamp = nowMs();
            observe({
                type: interruptedType,
                source: detail.source || 'cat-mind-runner',
                tier: detail.tier || runtimeState.tier,
                timestamp: interruptionTimestamp + 0.001,
                detail: actionDetail,
            });
        }
    }

    function installObservationListeners() {
        window.addEventListener(EVENT_NAMES.CAT_LOCAL_ACTIVE_CHANGE, function (event) {
            syncCatAppearanceLifecycle(event && event.detail);
        });
        window.addEventListener('neko:goodbye-state-cleared', function (event) {
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
            syncCatAppearanceLifecycle({
                active: false,
                reason: detail.reason || 'goodbye-state-cleared',
                discardReturnSummary: true,
            });
        });
        window.addEventListener('neko:auto-goodbye:state-change', function (event) {
            var detail = event && event.detail;
            observeTierChange(detail);
            observeGlobalUserActivity(detail);
        });
        window.addEventListener('neko:idle-cat1-playground-state', function (event) {
            if (event.detail?.reason === 'acquire' || event.detail?.active === false) runtimeState.hiss.clearInputs();
        });
        window.addEventListener('neko:return-ball-manual-move', function (event) {
            observeReturnBallManualMove(event && event.detail);
        });
        window.addEventListener('neko:idle-return-ball-state', function (event) {
            observeIdleReturnBallState(event && event.detail);
        });
        window.addEventListener('neko:thought-bubble-pop', function (event) {
            observeThoughtBubblePop(event && event.detail);
        });
        window.addEventListener(EVENT_NAMES.OBSERVATION, function (event) {
            observeExternalObservation(event && event.detail);
        });
        window.addEventListener(EVENT_NAMES.ACTION_RESULT, function (event) {
            observeActionResult(event && event.detail);
        });
        window.addEventListener('neko:idle-chat-minimized-state', function (event) {
            observeDesktopChatMinimized(event && event.detail);
        });
        window.addEventListener('neko:idle-chat-compact-surface-state', function (event) {
            observeCompactSurface(event && event.detail);
        });
        window.addEventListener('neko:compact-surface-layout-change', function (event) {
            observeCompactSurface(event && event.detail);
        });
        window.addEventListener('react-chat-window:chat-surface-mode-change', function (event) {
            observeChatSurfaceMode(event && event.detail);
        });
    }

    function getState(snapshotAt?: number): MindSnapshot {
        var timestamp = Number.isFinite(Number(snapshotAt)) ? Number(snapshotAt) : nowMs();
        var emotions = runtimeState.emotions.read(timestamp);
        return {
            active: runtimeState.active,
            entry: runtimeState.entry,
            tier: runtimeState.tier,
            enteredAt: runtimeState.enteredAt,
            updatedAt: runtimeState.updatedAt,
            durationSeconds: currentDurationSeconds(),
            fields: clonePlain(runtimeState.fields),
            emotions: emotions,
            appearance: runtimeState.emotions.appearance(emotions),
            recentEventCount: runtimeState.recentEvents.length,
            recentCatInteractionTimes: runtimeState.recentCatInteractionTimes.slice(),
            pendingActionRequest: clonePlain(runtimeState.scheduler.pendingActionRequest),
            activeAction: clonePlain(runtimeState.scheduler.activeAction),
            actionCooldowns: getActiveActionCooldownSnapshot(timestamp),
            clock: {
                lastTickAt: runtimeState.clock.lastTickAt,
                lastUserInteractionAt: runtimeState.clock.lastUserInteractionAt,
                lastActionStartedAt: runtimeState.clock.lastActionStartedAt,
                lastConfirmedActionStartedAt: runtimeState.clock.lastConfirmedActionStartedAt,
                dragInterruptionRecoveryActive: runtimeState.clock.dragInterruptionRecoveryActive,
            },
            lastResetReason: runtimeState.lastResetReason,
            returnSummaryDraft: clonePlain(runtimeState.returnSummaryDraft),
        };
    }

    function getRecentEvents() {
        return clonePlain(runtimeState.recentEvents) || [];
    }

    function getReturnSummaryDraft() {
        return clonePlain(runtimeState.returnSummaryDraft);
    }

    function consumeReturnSummaryDraft() {
        var summary = clonePlain(runtimeState.returnSummaryDraft);
        runtimeState.returnSummaryDraft = null;
        return summary;
    }

    window.NekoCatMindContract = Object.freeze({
        EVENT_NAMES: EVENT_NAMES,
        DEBUG_SETTING_KEY: DEBUG_SETTING_KEY,
        DEBUG_QUERY_PARAM: DEBUG_QUERY_PARAM,
        OBSERVATION_PAYLOAD_FIELDS: OBSERVATION_PAYLOAD_FIELDS,
        OBSERVATION_TYPES: OBSERVATION_TYPES,
        TIERS: TIERS,
        ACTION_IDS: ACTION_IDS,
        CAT1_IDLE_RANDOM_POLICY: CAT1_IDLE_RANDOM_POLICY,
        IDLE_RANDOM_POLICY_BY_TIER: IDLE_RANDOM_POLICY_BY_TIER,
        isDebugEnabled: isDebugEnabled,
    });

    window.nekoCatMind = Object.freeze({
        getState: getState,
        getRecentEvents: getRecentEvents,
        settleBodyActivity: settleBodyActivity,
        getAppearanceState: getAppearanceState,
        recordCatImpact: recordCatImpact,
        recordYarnInteraction: recordYarnInteraction,
        recordCatBodyPoke: function () { return runtimeState.hiss.record(nowMs(), true, false); },
        confirmCatHissPlayback: function () { runtimeState.hiss.started(); },
        getReturnSummaryDraft: getReturnSummaryDraft,
        consumeReturnSummaryDraft: consumeReturnSummaryDraft,
        getDebugSnapshot: getDebugSnapshot,
        getDebugTimeline: getDebugTimeline,
        exportDebugTimeline: exportDebugTimeline,
        clearDebugTimeline: clearDebugTimeline,
        recordDecision: recordDecision,
        acknowledgeActionRequest: acknowledgeActionRequest,
        observe: observe,
        reset: resetRuntime,
    });

    installObservationListeners();
}
