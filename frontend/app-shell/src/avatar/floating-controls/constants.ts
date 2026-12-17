/**
 * frontend/app-shell/src/avatar/floating-controls/constants.ts
 * Pure leaf constants shared across `avatar-ui-buttons-base` modules.
 * Zero imports and strictly zero top-level side effects.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */


export const NEKO_YUI_GUIDE_LOCK_SPOTLIGHT_DEFAULT_BOTTOM_PX = 112;

export const _NEKO_IDLE_TIER_NONE = 'none';
export const _NEKO_IDLE_TIER_CAT1 = 'cat1';
export const _NEKO_IDLE_TIER_CAT2 = 'cat2';
export const _NEKO_IDLE_TIER_CAT3 = 'cat3';
export const _NEKO_IDLE_RETURN_BUTTON_SELECTOR = '#live2d-btn-return, #vrm-btn-return, #mmd-btn-return, #pngtuber-btn-return';
export const _NEKO_CAT_IDLE_OBSERVATION_SOURCE_EVENT = 'neko:cat-mind:observation';
export const _NEKO_CAT_MIND_ACTION_REQUEST_EVENT = 'neko:cat-mind:action-request';
export const _NEKO_CAT_MIND_ACTION_RESULT_EVENT = 'neko:cat-mind:action-result';
export const _NEKO_CAT_MIND_ACTION_IDS = Object.freeze({
    CAT1_SOCIAL_PING: 'cat1_social_ping',
    CAT1_EAT_SNACK: 'cat1_eat_snack',
    CAT1_SMALL_MOVE: 'cat1_small_move',
    CAT1_PLAY_YARN: 'cat1_play_yarn',
    CAT1_IDLE_RANDOM: 'cat1_idle_random',
    CAT2_IDLE_RANDOM: 'cat2_idle_random',
    CAT3_IDLE_RANDOM: 'cat3_idle_random',
    CAT2_NAP_FEEDBACK: 'cat2_nap_feedback',
    CAT3_SLEEP_FEEDBACK: 'cat3_sleep_feedback'
});
export const _NEKO_CAT_MIND_ACTION_RESULTS = Object.freeze({
    DONE: 'done', FAILED: 'failed', CANCELLED: 'cancelled', INTERRUPTED: 'interrupted'
});
export const _NEKO_CAT_IDLE_OBSERVATION_TYPES = Object.freeze({
    RAPID_DRAG: 'rapid_drag',
    CAT_HOVER_REACTION: 'cat_hover_reaction',
    CAT1_WALK_DONE_NEAR_CHAT: 'cat1_walk_done_near_chat',
    CAT1_STRETCH_DONE_NEAR_CHAT: 'cat1_stretch_done_near_chat',
    CAT1_LOCAL_PLAY_DONE: 'cat1_local_play_done',
    CAT1_LOCAL_PLAY_CANCELLED: 'cat1_local_play_cancelled',
    CAT1_COMPACT_TOP_EDGE_DONE: 'cat1_compact_top_edge_done',
    CAT1_COMPACT_TOP_EDGE_DROP: 'cat1_compact_top_edge_drop',
    EDGE_PEEK_AFTER_DRAG: 'edge_peek_after_drag'
});
export const _NEKO_GOODBYE_IDLE_APPEARANCE_CAT = 'cat';
export const _NEKO_GOODBYE_IDLE_APPEARANCE_BALL = 'ball';
export const _NEKO_GOODBYE_IDLE_APPEARANCE_ATTR = 'data-neko-goodbye-idle-appearance';
export const _NEKO_IDLE_CAT_AUDIO_ENABLED_STORAGE_KEY = 'neko.idleCatAudio.enabled';
export const _NEKO_IDLE_RETURN_TRANSITION_MS = 820;
export const _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS = 900;
export const _NEKO_IDLE_CAT1_SUBSTATE_IDLE = 'idle';
export const _NEKO_IDLE_CAT1_SUBSTATE_WALKING = 'walking-to-chat';
export const _NEKO_IDLE_CAT1_CHAT_GAP_PX = 24;
export const _NEKO_IDLE_CHAT_MINIMIZED_SIZE_PX = 51;
export const _NEKO_IDLE_CAT1_MINIMIZED_RIGHT_TO_LEFT_APPROACH_PX = 0;
// GNOME Wayland 的自带毛球发布真实的 58px 可见区域。CAT1 与毛球素材仍使用
// 各自的透明画布，因此这一条路径按素材坐标计算接触点，再应用实机截图校准。
export const _NEKO_IDLE_CAT1_NATIVE_YARN_ASSET_SIZE_PX = 116;
export const _NEKO_IDLE_CAT1_NATIVE_YARN_VISIBLE_SIZE_PX = 58;
export const _NEKO_IDLE_CAT1_NATIVE_YARN_BODY_LEFT_PX = 5;
export const _NEKO_IDLE_CAT1_NATIVE_YARN_BODY_RIGHT_PX = 90;
export const _NEKO_IDLE_CAT1_ASSET_SIZE_PX = 512;
export const _NEKO_IDLE_CAT1_IDLE_VISIBLE_LEFT_PX = 89;
export const _NEKO_IDLE_CAT1_IDLE_VISIBLE_RIGHT_PX = 394;
// 猫位于毛球左侧（朝右）时，截图与同时间 trace 显示待机和侧身素材均少走约 34px。
// 猫位于毛球右侧时容器终点保持不动，待机与侧身素材的 33px 校准由 CSS 按状态隔离。
export const _NEKO_IDLE_CAT1_NATIVE_YARN_LEFT_SIDE_CONTACT_CORRECTION_PX = 34;
export const _NEKO_IDLE_CAT1_NATIVE_YARN_VISUAL_ANCHOR_ATTR = 'data-neko-cat1-native-yarn-visual-anchor';
export const _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_ATTR = 'data-neko-cat1-native-yarn-side';
export const _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_LEFT = 'left';
export const _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_RIGHT = 'right';
export const _NEKO_IDLE_CAT1_MINIMIZED_BACKWARD_RETREAT_TOLERANCE_PX = 2;
// 容器属性名：本次走路提交的接近侧（true=站毛球左侧/朝右，false=站毛球右侧/朝左）。
export const _NEKO_IDLE_CAT1_WALK_SIDE_COMMIT_PROP = '__nekoIdleCat1WalkApproachLookRight';
export const _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE = 'compact-top-edge';
export const _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE = 'minimized-side';
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_OVERLAP_PX = 28;
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_SIDE_PADDING_PX = 12;
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_FOLLOW_DISTANCE_PX = 200;
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_REARM_DISTANCE_PX = 100;
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_SPEED_PX_PER_SEC = 1100;
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_STEP_PX = 210;
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT = 3;
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_PX = 52;
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_ANIMATION_MS = 360;
export const _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_COOLDOWN_MS = 900;
export const _NEKO_IDLE_CAT1_COMPACT_SURFACE_SETTLE_SYNC_MS = 160;
export const _NEKO_IDLE_CAT1_COMPACT_MIRROR_SETTLE_HIDE_DELAY_MS = 180;
export const _NEKO_IDLE_CAT1_WALK_ENTER_DISTANCE_PX = 180;
export const _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX = 14;
export const _NEKO_IDLE_CAT1_WALK_SPEED_PX_PER_SEC = 82;
export const _NEKO_IDLE_CAT1_WALK_MAX_SPEED_RATE = 1.5;
export const _NEKO_IDLE_CAT1_WALK_DISTANCE_INCREASE_THRESHOLD_PX = 6;
export const _NEKO_IDLE_CAT1_WALK_DISTANCE_GROWTH_FOR_MAX_RATE_PX = 220;
export const _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX = 24;
export const _NEKO_IDLE_CAT1_WALK_MIN_STEP_MS = 12;
export const _NEKO_IDLE_CAT1_WALK_MAX_STEP_MS = 48;
export const _NEKO_IDLE_CAT1_STRETCH_FINAL_HOLD_MS = 700;
export const _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MIN_MS = 3 * 1000;
export const _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MAX_MS = 18 * 1000;
export const _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MIN_MS = 30 * 1000;
export const _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MAX_MS = 90 * 1000;
export const _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MIN_MS = 2 * 60 * 1000;
export const _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MAX_MS = 5 * 60 * 1000;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MIN_MS = 5 * 1000;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MAX_MS = 90 * 1000;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MIN_MS = 90 * 1000;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MAX_MS = 3 * 60 * 1000;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MIN_MS = 3 * 60 * 1000;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MAX_MS = 5 * 60 * 1000;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DISTANCE_PX = 150;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX = 160;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX = 150;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC = 82;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DURATION_MS = 720;
export const _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DURATION_MS = 2200;
export const _NEKO_IDLE_CAT1_DESKTOP_PAIR_MOVE_SYNC_MIN_MS = 50;
// The settled-at-yarn branch predates Cat Mind: it is a local presentation
// choice between the play GIF and stretch, never an autonomous candidate.
export const _NEKO_IDLE_CAT1_WALK_FINISH_PLAY_PROBABILITY = 0.25;
export const _NEKO_IDLE_DESKTOP_CHAT_RECT_STALE_MS = 2500;
export const _NEKO_IDLE_DESKTOP_COMPACT_SURFACE_RECT_STALE_MS = 10 * 1000;
export const _NEKO_IDLE_RETURN_DRAG_PENDING_CLASS = 'is-drag-action-pending';
export const _NEKO_IDLE_RETURN_DRAG_ACTION_CLASS = 'is-drag-action';
export const _NEKO_IDLE_CAT1_PLAY_FINISHING_ATTR = 'data-neko-cat1-play-finishing';
export const _NEKO_IDLE_CAT1_PLAY_YARN_RELEASE_SIZE_PX = 51;
export const _NEKO_IDLE_CAT1_RAPID_DRAG_REACTION_MS = 5000;
export const _NEKO_IDLE_CAT1_RAPID_DRAG_WINDOW_MS = 1100;
export const _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_DISTANCE_PX = 28;
export const _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SPAN_MS = 420;
export const _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SUSTAINED_SPEED_PX_PER_SEC = 800;
export const _NEKO_IDLE_CAT1_RAPID_DRAG_REQUIRED_REVERSALS = 6;
export const _NEKO_IDLE_CAT1_RAPID_DRAG_REVERSE_DOT_THRESHOLD = 0;
export const _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO = 0.025;
export const _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO = 0.4;
export const _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES = Object.freeze([
    'is-cat1-edge-peek-left',
    'is-cat1-edge-peek-right',
    'is-cat1-edge-peek-top',
    'is-cat1-edge-peek-bottom',
    'is-cat1-edge-peek-top-left',
    'is-cat1-edge-peek-top-right',
    'is-cat1-edge-peek-bottom-left',
    'is-cat1-edge-peek-bottom-right'
]);
export const _NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS = 'is-thought-bubble-active';
export const _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS = 'is-thought-bubble-sleeping';
export const _NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS = 'is-thought-bubble-popping';
export const _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL = '/static/assets/neko-idle/thought-items/cloud-thought-bubble.gif';
export const _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_ASSET_URL = '/static/assets/neko-idle/thought-items/sleeping-zzz.gif';
export const _NEKO_IDLE_THOUGHT_BUBBLE_POP_ASSET_URL = '/static/assets/neko-idle/thought-items/cloud-thought-bubble-pop.gif';
export const _NEKO_IDLE_THOUGHT_BUBBLE_CATNIP_POUCH_URL = '/static/assets/neko-idle/thought-items/catnip-pouch.png';
export const _NEKO_IDLE_THOUGHT_BUBBLE_FISH_COOKIE_URL = '/static/assets/neko-idle/thought-items/fish-cookie.png';
export const _NEKO_IDLE_THOUGHT_BUBBLE_TOY_MOUSE_URL = '/static/assets/neko-idle/thought-items/toy-mouse.png';
export const _NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS = Object.freeze([
    _NEKO_IDLE_THOUGHT_BUBBLE_CATNIP_POUCH_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_FISH_COOKIE_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_TOY_MOUSE_URL
]);
export const _NEKO_IDLE_CAT1_QUESTION_MARK_ASSET_URL = '/static/assets/neko-idle/cat1-question-mark.png';
export const _NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS = 10 * 1000;
export const _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE = Object.freeze([
    'ArrowUp', 'ArrowUp', 'ArrowDown', 'ArrowDown',
    'ArrowLeft', 'ArrowLeft', 'ArrowRight', 'ArrowRight',
    'KeyB', 'KeyA', 'KeyB', 'KeyA'
]);
export const _NEKO_IDLE_CAT1_PLAYGROUND_GRAVITY_PX_PER_SECOND2 = 2600;
export const _NEKO_IDLE_CAT1_PLAYGROUND_MAX_DELTA_MS = 50;
export const _NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING = 0.992;
export const _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING = 0.988;
export const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ = 0.90;
export const _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION = 0.42;
export const _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION = 0.52;
export const _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC = 38;
export const _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION = 0.48;
export const _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC = 220;
export const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SWEEP_STEP_PX = 16;
// While a body is dragged, the push velocity it hands to the body it touches
// follows the measured drag speed instead of always using the flat
// _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC: slow drags nudge,
// fast swings keep the original push (never stronger than before).
export const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_SPEED_FACTOR = 0.45;
export const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_MIN_VELOCITY_PX_PER_SEC = 20;
// Per-frame decay of the measured drag speed while the pointer is held still.
export const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SPEED_DECAY_AT_60HZ = 0.85;
// Max distance one resolve pass may eject a body away from a dragged body;
// deeper overlaps separate over the following passes instead of teleporting.
export const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_EJECT_MAX_PX = 24;
export const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX = 24;
export const _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS = 56;
export const _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_BODY_MASS = 1;
export const _NEKO_IDLE_CAT1_PLAYGROUND_MIN_BODY_MASS = 0.2;
export const _NEKO_IDLE_CAT1_PLAYGROUND_MAX_BODY_MASS = 8;
export const _NEKO_IDLE_CAT1_PLAYGROUND_CAT_BODY_MASS = 2;
export const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS = 0.65;
export const _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_BODY_MASS = 5;
export const _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_CLICK_EVENT = 'neko:idle-cat1-playground-question-block-click';
export const _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE = 'cat1-playground-pair-move';
export const _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING = 0.986;
export const _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING = 0.88;
export const _NEKO_IDLE_CAT1_PLAYGROUND_MAX_ANGULAR_VELOCITY_RAD_PER_SEC = 14;
export const _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC = 0.02;
export const _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_SPEED_RAD_PER_SEC = 8;
export const _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD = 0.01;
export const _NEKO_IDLE_CAT1_PLAYGROUND_CAT_VISIBLE_INSET_RATIOS = Object.freeze({
    left: 112 / 512,
    top: 2 / 512,
    right: 97 / 512,
    bottom: 15 / 512
});
export const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS = Object.freeze({
    left: 62 / 512,
    top: 62 / 512,
    right: 62 / 512,
    bottom: 62 / 512
});
export const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS = Object.freeze({
    left: 20 / 512,
    top: 20 / 512,
    right: 20 / 512,
    bottom: 20 / 512
});
export const _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_VISIBLE_INSET_RATIOS = Object.freeze({
    left: 80 / 960,
    top: 60 / 960,
    right: 80 / 960,
    bottom: 60 / 960
});
export const _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC = 3;
export const _NEKO_IDLE_CAT1_PLAYGROUND_POINTER_SAMPLE_LIMIT = 5;
export const _NEKO_IDLE_CAT1_PLAYGROUND_MIN_CLICK_DRAG_PX = 5;
export const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS = 900;
export const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_ASSET_URL = '/static/assets/neko-idle/chat-minimized-yarn-ball-playground.png';
export const _NEKO_IDLE_CAT1_EAT_ASSET_SLOTS = Object.freeze([
    'action.cat1.eat',
    'action.cat1.eat_2',
    'action.cat1.eat_3'
]);
export const _NEKO_IDLE_CAT1_EAT_SOUND_VOLUME = 0.12;
export const _NEKO_IDLE_CAT1_EAT_SOUND_FALLBACK_MS = 5000;
export const _NEKO_IDLE_CAT1_PLAY_SOUND_VOLUME = 0.10;
export const _NEKO_IDLE_CAT1_CHAT_HISS_SOUND_VOLUME = 0.12;
export const _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS = 5000;
export const _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS = 8000;
export const _NEKO_IDLE_THOUGHT_BUBBLE_POP_VISIBLE_MS = 540;
export const _NEKO_IDLE_CAT1_LAYER_REQUEST_HEARTBEAT_MS = 250;
export const _NEKO_IDLE_CAT1_LAYER_FOLLOW_REASSERT_MS = 80;
export const _NEKO_IDLE_CAT1_LAYER_RELEASE_DELAY_MS = 2600;
export const _NEKO_IDLE_CAT1_AMBIENT_SOUND_INTERVAL_MS = 3 * 60 * 1000;
export const _NEKO_IDLE_CAT1_AMBIENT_SOUND_VOLUME = 0.10;
export const _NEKO_IDLE_CAT1_DRAG_SOUND_VOLUME = 0.12;
export const _NEKO_IDLE_CAT1_DRAG_SOUND_FADE_OUT_MS = 900;
export const _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX = '99999';
export const _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX = '100050';
export const _NEKO_IDLE_SLEEP_SOUND_INTERVAL_MS = 5 * 60 * 1000;
export const _NEKO_IDLE_SLEEP_SOUND_VOLUME = 0.06;
