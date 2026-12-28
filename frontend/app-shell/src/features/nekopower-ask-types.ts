import type { NekoIconsApi } from '../foundation/neko-icons-types';

/** Wire fields consumed from /api/agent/questions and nekopower_question frames. */
export type TranslationParams = Record<string, unknown>;
type PermissionChoice = 'once' | 'session' | 'always' | 'deny';

interface SettingDiffInput {
    field?: string;
    label?: string;
    key?: string;
    before?: unknown;
    after?: unknown;
    old?: unknown;
    new?: unknown;
    old_value?: unknown;
    new_value?: unknown;
    before_inherited?: boolean;
}

type SettingInput = {
    setting_key?: string;
    target_name?: string;
    target_gender?: string;
    risk?: string;
    via?: string;
    action_kind?: string;
    warning?: string;
    restarts_session?: boolean;
    clears_recent_history?: boolean;
    conflict_warnings?: Array<string | { code?: string; ui_location_id?: string; message?: string }>;
    diffs?: SettingDiffInput[];
    diff_items?: SettingDiffInput[];
};

interface QuestionDetail extends SettingInput {
    setting_change?: SettingInput;
    command?: string;
    path?: string;
    cwd?: string;
    title?: string;
    tool?: string;
    content_to?: string;
    preset?: string;
    used?: number;
    more?: number;
    count?: number;
    by?: string;
    member?: string;
    into?: string;
    approval_id?: string;
    approval_kind?: string;
    target_scope?: string;
    ultra_high_risk_category?: string;
    desktop_only?: boolean;
    limit_key?: string;
    delta?: number;
    proposed_effective?: number;
    duration_hours?: number;
    unit?: string;
    reason?: string;
    evidence_excerpt?: string;
}

type QuestionText = {
    id?: string;
    header?: string;
    header_key?: string;
    question?: string;
    question_key?: string;
    question_params?: TranslationParams;
};

interface ChoiceQuestion extends QuestionText {
    multi_select?: boolean;
    options?: Array<string | {
        value?: string;
        label?: string;
        label_key?: string;
        description?: string;
        description_key?: string;
        role?: string;
    }>;
}

// Local settings approvals may flatten setting_change onto the question itself.
export type AgentQuestion = QuestionText & SettingInput & {
    kind?: string;
    domain?: string;
    category?: string;
    key?: string;
    title_key?: string;
    line?: string;
    line_cut?: boolean;
    detail?: QuestionDetail;
    details?: string;
    wording?: string;
    subject?: string;
    subject_cut?: boolean;
    subject_parts?: string[];
    content_to?: string;
    content_to_cut?: boolean;
    content_to_parts?: string[];
    plan_approval?: boolean;
    plan_text?: string;
    plan_summary?: string;
    plan_path?: string;
    options?: PermissionChoice[];
    choices?: PermissionChoice[];
    questions?: ChoiceQuestion[];
};

export interface WaitingQuestion {
    task_id: string;
    title?: string;
    question: AgentQuestion;
    route?: string;
    lanlan_name?: string;
}

export type QuestionFrame = Omit<WaitingQuestion, 'question'> & {
    type?: 'nekopower_question';
    action_scope?: string;
    // Direct controller frame only. Old pages see a closed card.
    window_confirmation?: {
        question: string;
        overview_request_id: string;
        window_id: string;
        window_number: number;
        expires_in_ms: number;
    };
    question?: AgentQuestion | null;
    question_id?: string;
};

export interface QuestionsResponse {
    questions?: WaitingQuestion[];
    agent_unreadable?: boolean;
    governance_unavailable?: boolean;
}

export interface WaitingSnapshot {
    rows: WaitingQuestion[];
    agentUnreadable: boolean;
    governanceUnavailable: boolean;
}

export interface Answer {
    choice?: PermissionChoice | 'yes' | 'no';
    text?: string;
    note?: string;
    selected?: Record<string, string[]>;
}

export interface AnswerResponse {
    code?: string;
    error_code?: string;
    detail?: { code?: string };
    note_taken?: boolean;
}

export interface AnswerResult {
    ok: boolean;
    stale: boolean;
    noteLost: boolean;
    unsure?: boolean;
    gone?: boolean;
}

// Normalized values shared by the narrow HUD and the message-card view.
export interface SettingConflictWarning {
    code: string;
    uiLocationId: string;
    message: string;
}

export interface SettingChangeView {
    settingKey: string;
    risk: string;
    isPersona: boolean;
    via: string;
    targetName: string;
    restartsSession: boolean;
    clearsRecentHistory: boolean;
    conflictWarnings: SettingConflictWarning[];
    diffs: Array<{ field: string; before: string; after: string }>;
    hasLongDiff: boolean;
}

export interface AskOption {
    label: string;
    description: string;
    role: string;
    value?: string;
    labelKey?: string;
    descriptionKey?: string;
}

export interface AskQuestion {
    id: string;
    header: string;
    text: string;
    options: AskOption[];
    multi: boolean;
    headerKey?: string;
    questionKey?: string;
    questionParams?: Record<string, string>;
}

export interface AskView {
    id: string;
    shape: 'permission' | 'confirmation' | 'questions' | 'words';
    header: string;
    line: string;
    whole: string;
    cwd: string;
    needsWhole: boolean;
    requireWholeBeforeApprove: boolean;
    category: string;
    lineCut: boolean;
    wholeBlocked: boolean;
    planApproval: boolean;
    planText: string;
    planPath: string;
    planSummary: string;
    settingChange: SettingChangeView | null;
    isSelfSetting: boolean;
    isSelfPersona: boolean;
    governanceApproval: {
        approvalId: string;
        approvalKind: string;
        actionKind: string;
        targetScope: string;
        ultraHighRiskCategory: string;
        desktopOnly: boolean;
        limitKey: string;
        delta: number | null;
        proposedEffective: number | null;
        durationHours: number | null;
        unit: string;
        reason: string;
        evidenceExcerpt: string;
    } | null;
    isGovernanceApproval: boolean;
    options: PermissionChoice[];
    questions: AskQuestion[];
    quick: boolean;
}

export interface PowerDetailRef {
    page: 'commission' | 'familiar' | 'plugin';
    commission?: string;
    familiar?: string;
    plugin?: string;
    project?: string;
    tab?: 'overview' | 'trace' | 'diff' | 'plan' | 'artifacts' |
        'familiars' | 'activity' | 'rules' | 'notes' | 'reviews' | 'preferences';
}

export interface AskTarget {
    taskId: string;
    detailRef?: PowerDetailRef;
}

export interface RenderOptions extends AskTarget {
    question: AgentQuestion;
    look?: 'nk';
    noNote?: boolean;
    hideDetail?: boolean;
    settle?: boolean;
    onGive?(button: HTMLButtonElement | null, input: HTMLInputElement | null): boolean | void;
    onNoteLost?(message: string): void;
    onResult?(result: AnswerResult): void;
}

export type AskButton = HTMLButtonElement & { _navOnly?: boolean; _personaDiffGated?: boolean };
export type AskBox = HTMLDivElement & { settle(): void };
export type ButtonVariant = 'primary' | 'secondary' | 'ghost';

export interface AskControls {
    createButton(options: { label: string; variant: ButtonVariant; size: 'sm'; icon?: string }): HTMLButtonElement;
    createField(options: { placeholder: string; ariaLabel: string; width: string }): {
        input: HTMLInputElement;
        element: HTMLElement;
    };
}

export interface AskBlock {
    type: 'nekopower_ask';
    taskId: string;
    questionId: string;
    question: AgentQuestion;
    title: string;
    state: 'pending' | 'sending' | 'answered' | 'closed';
    noNote?: boolean;
    answer?: string;
    notice?: string;
}

export interface ChatMessage {
    id: string;
    blocks?: Array<{ type: string }>;
}

export interface AskMessage extends ChatMessage {
    role: 'system';
    author: string;
    time: string;
    createdAt: number;
    blocks: AskBlock[];
}

export interface AskCard {
    message: AskMessage;
    questionId: string;
    whose: string;
    looking?: boolean;
    watched?: boolean;
}

export interface AskChatHost {
    appendMessage(message: AskMessage): void;
    updateMessage(id: string, patch: Pick<AskMessage, 'blocks'>): void;
    removeMessage?(id: string): void;
    getState?(): { messages?: ChatMessage[] } | null;
    restoreWebAskHistory?(character: string): void;
    openWindow?(options: { source: 'user' }): void;
}

export interface NekoPowerAsk {
    view(question: AgentQuestion): AskView;
    classifyHudTier(question: AgentQuestion, shown?: AskView): 'light' | 'words' | 'heavy';
    buildDetailRef(options: AskTarget, shown?: AskView): PowerDetailRef | null;
    focusChatForApproval(options: AskTarget, shown?: AskView): boolean;
    // Missing on old hosts, null while the controller has no local overview.
    onWindowQuestion?: ((frame: QuestionFrame) => void) | null;
    answer(taskId: string, questionId: string, given: Answer,
        target?: { windowId: string; scope: string }): Promise<AnswerResult>;
    waiting(): Promise<WaitingQuestion[] | null>;
    render(options: RenderOptions): AskBox;
    receive(frame: QuestionFrame): void;
    sync(): Promise<void>;
    rehydrate(): void;
    shownAnswer(given: Answer, shown?: AskView): string;
    word(name: string, vars?: TranslationParams): string;
    SETTLE_MS: number;
    ANSWER_MS: number;
    RECHECK_MS: number;
    RECHECKS: number;
    RECHECK_SLOW_MS: number;
    READ_MS: number;
}

interface AskEvents {
    'DOMContentLoaded': undefined;
    'neko:action-scope-changed': undefined;
    'neko:websocket-disconnected': { source?: string };
    'react-chat-window:messages-cleared': undefined;
    'react-chat-window:messages-replaced': { historyRestore?: boolean };
    'react-chat-window:action': {
        action?: { action?: string; payload?: Answer & { taskId?: string; questionId?: string } };
    };
}

export interface AskWindow {
    location: Location;
    lanlan_config?: { lanlan_name?: string };
    __NEKO_MULTI_WINDOW__?: boolean;
    nekoTerminalControl?: { actionScope?(): string; isReadonly?(): boolean };
    appState?: { socket?: WebSocket | null };
    nekoPet?: { focusChatWindow?(options: { reason: 'heavy_ask'; taskId: string; questionId: string }): void };
    nekoLocalMutationSecurity?: {
        refreshToken?(): Promise<unknown>;
        getMutationHeaders?(): Record<string, string> | Promise<Record<string, string>>;
    };
    nekoChatHistory?: object;
    nekoCrossWindowBus?: import('../foundation/messaging-types').CrossWindowBus;
    safeT?(key: string, options?: string | TranslationParams): string;
    t?(key: string, options?: string | TranslationParams): string;
    AgentHUD?: { openPowerWindow?(ref: PowerDetailRef): void };
    NekoUI?: AskControls;
    NekoIcons?: NekoIconsApi;
    reactChatWindowHost?: AskChatHost;
    NekoPowerAsk: NekoPowerAsk;
    addEventListener<K extends keyof AskEvents>(type: K, listener: (event: CustomEvent<AskEvents[K]>) => void): void;
}
