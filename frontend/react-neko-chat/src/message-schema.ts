import { z } from 'zod';
import {
  avatarInteractionPayloadSchema,
  avatarToolStatePayloadSchema,
  type AvatarInteractionPayload,
  type AvatarToolStatePayload,
} from './avatar-tools/protocol';

export {
  avatarInteractionPayloadSchema,
  avatarToolStatePayloadSchema,
};
export type {
  AvatarInteractionPayload,
  AvatarToolStatePayload,
};

// 宿主回调统一走这里。zod 3 的 .args(...) 隐含 rest(z.unknown())，多传参数（例如 React 事件对象）
// 不会被拒；zod 4 的 .input([...]) 默认不带 rest，所以在这里统一补上，新增回调时不会漏。
// 返回值默认钉死为 void；需要把返回值交还宿主的（如截图）显式传 output。
function makeHostCallback<const Args extends z.core.util.TupleItems, Out extends z.ZodType>(args: Args, output: Out) {
  return z.function().input(args, z.unknown()).output(output);
}
// 重载：不传 output 时类型和运行时都固定为 void；要别的返回值类型必须显式传 output，
// 避免"泛型写了 Out 却没传 output"时类型与运行时校验不一致。
function hostCallback<const Args extends z.core.util.TupleItems>(
  args: Args,
): ReturnType<typeof makeHostCallback<Args, z.ZodVoid>>;
function hostCallback<const Args extends z.core.util.TupleItems, Out extends z.ZodType>(
  args: Args,
  output: Out,
): ReturnType<typeof makeHostCallback<Args, Out>>;
function hostCallback(args: z.core.util.TupleItems, output: z.ZodType = z.void()) {
  return makeHostCallback(args, output);
}

const messageActionSchema = z.object({
  id: z.string().min(1),
  label: z.string().min(1),
  action: z.string().min(1),
  variant: z.enum(['primary', 'secondary', 'danger']).optional(),
  disabled: z.boolean().optional(),
  payload: z.record(z.string(), z.unknown()).optional(),
});

const textBlockSchema = z.object({
  type: z.literal('text'),
  text: z.string(),
  // 纯文本渲染（串门台词等不可信来源）：不进 SmartTextBlock / ReactMarkdown，链接 / 图片语法原样显示、
  // 不加载远程图片。必须在 schema 里声明——z.object 默认剥掉未声明的键，不声明就到不了渲染层
  plain_text: z.boolean().optional(),
});

const imageBlockSchema = z.object({
  type: z.literal('image'),
  url: z.string().min(1),
  alt: z.string().optional(),
  width: z.number().finite().positive().optional(),
  height: z.number().finite().positive().optional(),
});

const linkBlockSchema = z.object({
  type: z.literal('link'),
  url: z.string().min(1),
  title: z.string().optional(),
  description: z.string().optional(),
  siteName: z.string().optional(),
  thumbnailUrl: z.string().optional(),
});

const statusBlockSchema = z.object({
  type: z.literal('status'),
  tone: z.enum(['info', 'success', 'warning', 'error']).optional(),
  text: z.string(),
});

// Frontend-only "she has a topic she'd like to bring up" teaser, shown just
// before a proactive deep-topic opener. Backend sends only the character name
// (no LLM-context text); the dedicated TopicHintBubble renders localized copy.
export const htmlCardBlockSchema = z.object({
  type: z.literal('html_card'),
  cardId: z.string().min(1),
  pluginId: z.string().min(1),
  targetLanlan: z.string().min(1),
  presentation: z.enum(['chat', 'agent']).optional(),
  html: z.string(),
  css: z.string().default(''),
  summary: z.string(),
  actions: z.record(z.string(), z.object({
    entry: z.string().min(1),
    args: z.record(z.string(), z.unknown()).optional(),
  })).default({}),
});
export type HtmlCard = z.infer<typeof htmlCardBlockSchema>;
export type HtmlCardInput = z.input<typeof htmlCardBlockSchema>;

const topicHintBlockSchema = z.object({
  type: z.literal('topic-hint'),
  // Trim before length check so a whitespace-only author is rejected, matching
  // the trim the bubble does at render time.
  author: z.string().trim().min(1),
});

const buttonGroupBlockSchema = z.object({
  type: z.literal('buttons'),
  buttons: z.array(messageActionSchema),
});

const composerAttachmentSchema = z.object({
  id: z.string().min(1),
  url: z.string().min(1),
  alt: z.string().optional(),
});

// `full` is the frozen legacy surface (full chat window) revived alongside the
// active `compact` floating bar and `minimized` ball. The host dispatcher routes
// `full` to the isolated FullChatSurface; `compact`/`minimized` stay on the
// active App. Keep all three valid at the parse boundary.
const chatSurfaceModeSchema = z.enum(['full', 'compact', 'minimized']);
const compactChatStateSchema = z.enum(['default', 'options', 'input']);

const galgameOptionSchema = z.object({
  label: z.string().min(1),
  text: z.string().min(1),
});

const theaterHistoryEntrySchema = z.object({
  id: z.string().min(1),
  type: z.enum(['player_action', 'narration', 'dialogue', 'ending']),
  text: z.string(),
  author: z.string().optional(),
  displayKind: z.enum(['action', 'scene']).optional(),
  status: z.enum(['streaming', 'sent']).optional(),
});

const theaterPresentationSchema = z.object({
  active: z.boolean(),
  phase: z.enum(['inactive', 'loading', 'performing', 'awaiting_player', 'evaluating', 'ending', 'ended', 'returning_selector']),
  storyTitle: z.string().optional(),
  history: z.array(theaterHistoryEntrySchema).optional(),
  suggestedInputs: z.array(z.string()).optional(),
  busy: z.boolean().optional(),
  sessionEnded: z.boolean().optional(),
  errorMessage: z.string().optional(),
  // 用量提示独立于历史消息，刷新后不伪造上一轮账单。
  tokenUsage: z.object({ summary: z.string(), detail: z.string() }).nullable().optional(),
  draftRestore: z.object({ id: z.string().min(1), text: z.string() }).nullable().optional(),
  ordinaryDraftRestore: z.object({ id: z.string().min(1), text: z.string() }).nullable().optional(),
});

// Generic ChoicePrompt — composer-anchored "AI 给你出几个选项" UI 组件抽象。
//
// 当前 source：
//   - 'galgame'           ：旧路径（galgameOptions / onGalgameOptionSelect 依然
//                           保留 BC，本框架不替换它，作为渐进迁移目标）
//   - 'mini_game_invite'  ：mini-game 邀请三选项（accept / decline / later）
//   - 'new_user_icebreaker'：七日教程结束后的预置破冰二选项
//
// 未来扩展：
//   - 'tutorial_step' / 'plugin_action' / ...
//   - 当需要"对话框 + avatar 旁边同步显示"时，加 placement: 'composer' | 'avatar'
//     | 'both'，不破坏 wire-format。
//
// option.choice 是后端 wire-format 标识符（accept/decline/later 之类），点击
// 时回传给 onChoiceSelect；UI 显示用 option.label。
const choiceOptionSchema = z.object({
  choice: z.string().min(1),  // wire id (accept/decline/later/...)
  label: z.string().min(1),   // 显示文本
});

const choicePromptSourceSchema = z.enum(['galgame', 'mini_game_invite', 'new_user_icebreaker']);

const choicePromptSchema = z.object({
  source: choicePromptSourceSchema,
  options: z.array(choiceOptionSchema).min(1),
  sessionId: z.string().optional(),
  gameType: z.string().optional(),
}).nullable();

// 串门工具条（compact 输入框上方）：宿主给状态文字与按钮，点按钮回传 id；不含任何业务逻辑
const visitBarActionSchema = z.object({
  id: z.string().min(1),
  label: z.string().min(1),
  variant: z.enum(['primary', 'secondary', 'danger']).optional(),
  disabled: z.boolean().optional(),
  pressed: z.boolean().optional(),
});

const visitBarSchema = z.object({
  badge: z.string().optional(),
  tone: z.enum(['idle', 'waiting', 'active', 'warning']).optional(),
  detail: z.string().optional(),
  actions: z.array(visitBarActionSchema).max(6),
}).nullable();

const avatarToolMenuOpenRequestSchema = z.object({
  id: z.string().min(1),
  open: z.boolean(),
  reason: z.string().optional(),
}).nullable();

const compactToolFanOpenRequestSchema = z.object({
  id: z.string().min(1),
  open: z.boolean(),
  reason: z.string().optional(),
}).nullable();

const compactHistoryOpenRequestSchema = z.object({
  id: z.string().min(1),
  open: z.boolean(),
  reason: z.string().optional(),
}).nullable();

export const COMPACT_TOOL_WHEEL_POSITIONS = 7;

const compactToolWheelRotateRequestSchema = z.object({
  id: z.string().min(1),
  // 1 rotates clockwise, -1 rotates counter-clockwise.
  direction: z.union([z.literal(1), z.literal(-1)]),
  stepCount: z.number().int().positive().max(COMPACT_TOOL_WHEEL_POSITIONS),
  reason: z.string().optional(),
  forceFast: z.boolean().optional(),
}).nullable();

const compactToolWheelIndexRequestSchema = z.object({
  id: z.string().min(1),
  index: z.number().int().min(0).max(COMPACT_TOOL_WHEEL_POSITIONS - 1),
  reason: z.string().optional(),
}).nullable();

const musicRecommendationBlockSchema = z.object({
  type: z.literal('music_recommendation'),
  recommendationId: z.string().uuid(),
  track: z.object({ name: z.string(), artist: z.string(), url: z.string().min(1), cover: z.string() }),
  state: z.enum(['pending', 'saving', 'accepted', 'skipped', 'playing', 'paused', 'ended', 'stopped', 'failed', 'unavailable']),
  error: z.boolean().optional(),
  autoPlayAt: z.number().finite().nonnegative().optional(),
  expiresAt: z.number().finite().nonnegative().optional(),
});

const proactiveRecommendationBlockSchema = z.object({
  type: z.literal('proactive_recommendation'),
  recommendationId: z.string().uuid(),
  category: z.enum(['news', 'community', 'video', 'personal', 'meme', 'vision', 'window', 'chat', 'web', 'work_break', 'anti_slack']),
  dismissed: z.boolean().optional(),
  directDelivery: z.boolean().optional(),
  content: z.object({ title: z.string(), source: z.string(), url: z.string() }),
  state: z.enum(['pending', 'saving', 'accepted', 'skipped', 'unavailable']),
  error: z.boolean().optional(),
  expiresAt: z.number().finite().nonnegative().optional(),
});

// What a NekoPower commission asks the user, answered on the card (NekoPowerAskBlock). The
// question is handed over as the agent process has it; the card reads what it knows of it.
// `state` is the host's: it sends the answer and says how that fared.
const nekopowerAskBlockSchema = z.object({
  type: z.literal('nekopower_ask'),
  taskId: z.string().min(1),
  questionId: z.string(),
  title: z.string(),
  question: z.record(z.string(), z.unknown()),
  state: z.enum(['pending', 'sending', 'answered', 'closed']),
  // What it was answered with, in words; and what there is to say of how that went.
  answer: z.string().optional(),
  notice: z.string().optional(),
  // Nothing can take a sentence added to an approval (a plugin does the work).
  noNote: z.boolean().optional(),
});

export const powerDetailRefSchema = z.object({
  page: z.enum(['commission', 'familiar']),
  commission: z.string().min(1).optional(),
  familiar: z.string().min(1).optional(),
  project: z.string().min(1).optional(),
  tab: z.enum([
    'overview', 'trace', 'diff', 'plan', 'artifacts',
    'familiars', 'activity', 'rules', 'notes', 'reviews', 'preferences',
  ]).optional(),
});

export interface UiNoticeNode {
  key?: string;
  params?: Record<string, unknown>;
  fallback?: string;
  parts?: Array<string | UiNoticeNode>;
  prefix_text?: string;
  has_prefix?: boolean;
  joiner?: string;
}

export const uiNoticeNodeSchema: z.ZodType<UiNoticeNode> = z.lazy(() =>
  z.object({
    key: z.string().optional(),
    params: z.record(z.string(), z.unknown()).optional(),
    fallback: z.string().optional(),
    parts: z.array(z.union([z.string(), uiNoticeNodeSchema])).optional(),
    prefix_text: z.string().optional(),
    has_prefix: z.boolean().optional(),
    joiner: z.string().optional(),
  }),
);

export const taskOutcomeBlockSchema = z.object({
  type: z.literal('task_outcome'),
  commissionId: z.string().min(1),
  status: z.enum(['completed', 'failed', 'blocked', 'cancelled']),
  title: z.string().min(1),
  familiar: z.object({
    title: z.string().min(1),
    preset: z.string().optional(),
    level: z.number().int().nonnegative().optional(),
    leveled: z.boolean().optional(),
    reached: z.number().int().positive().nullable().optional(),
  }).optional(),
  highlights: z.array(z.string().min(1)).max(3).optional(),
  errorPreview: z.string().optional(),
  uiNotice: uiNoticeNodeSchema.optional(),
  artifacts: z.array(z.object({
    url: z.string().min(1),
    caption: z.string().optional(),
    mime: z.string().optional(),
  })).max(4).optional(),
  detailRef: powerDetailRefSchema,
}).superRefine((block, ctx) => {
  if (block.detailRef.page === 'commission' && !block.detailRef.commission) {
    ctx.addIssue({
      code: 'custom',
      path: ['detailRef', 'commission'],
      message: 'detailRef.commission is required when detailRef.page is "commission"',
    });
  }
});

export const messageBlockSchema = z.discriminatedUnion('type', [
  textBlockSchema,
  // A sent voice message. The recording itself is not stored; audioUrl is an
  // optional same-session object URL for playback.
  z.object({
    type: z.literal('audio_message'),
    durationMs: z.number().int().nonnegative(),
    transcript: z.string().optional(),
    audioUrl: z.string().optional(),
  }),
  imageBlockSchema,
  linkBlockSchema,
  statusBlockSchema,
  buttonGroupBlockSchema,
  topicHintBlockSchema,
  htmlCardBlockSchema,
  musicRecommendationBlockSchema,
  proactiveRecommendationBlockSchema,
  nekopowerAskBlockSchema,
  taskOutcomeBlockSchema,
]);

const turnIdSchema = z.preprocess((value) => {
  if (value === null || value === undefined || value === '') {
    return undefined;
  }
  return value;
}, z.string().min(1).optional());

// Any one emoji (owner decision D20): one grapheme matched whole as an emoji
// sequence (keycap, flag, tag flag, or pictographs with emoji presentation or
// the variation selector, skin tones and joiners). Plain text, letters, digits,
// text-style symbols and emoji carrying other marks are refused.
const REACTION_EMOJI_SEQUENCE = /^(?:[0-9#*]\u{FE0F}?\u{20E3}|\p{Regional_Indicator}\p{Regional_Indicator}|\u{1F3F4}[\u{E0020}-\u{E007E}]+\u{E007F}|(?:(?:\p{Emoji_Presentation}\u{FE0F}?|\p{Extended_Pictographic}\u{FE0F})\p{Emoji_Modifier}?|\p{Extended_Pictographic}\p{Emoji_Modifier})(?:\u{200D}\p{Extended_Pictographic}\u{FE0F}?\p{Emoji_Modifier}?)*)$/u;
type GraphemeSegmenter = { segment(input: string): Iterable<unknown> };
type GraphemeSegmenterCtor = new (locale: undefined, options: { granularity: 'grapheme' }) => GraphemeSegmenter;
// Intl.Segmenter is in every runtime the chat window ships to, but not in this project's TS lib.
const SegmenterCtor = typeof Intl !== 'undefined'
  ? (Intl as unknown as { Segmenter?: GraphemeSegmenterCtor }).Segmenter
  : undefined;
const reactionGraphemes: GraphemeSegmenter | null = typeof SegmenterCtor === 'function'
  ? new SegmenterCtor(undefined, { granularity: 'grapheme' })
  : null;

export function isSingleReactionEmoji(value: string): boolean {
  if (!value || value !== value.trim() || !REACTION_EMOJI_SEQUENCE.test(value)) return false;
  if (reactionGraphemes) return Array.from(reactionGraphemes.segment(value)).length === 1;
  return Array.from(value).length <= 8;
}

export const messageReactionSchema = z.object({
  emoji: z.string().refine(isSingleReactionEmoji, { message: 'reaction must be one emoji' }),
  author: z.string().trim().min(1),
});

export const chatMessageSchema = z.object({
  id: z.string().min(1),
  role: z.enum(['user', 'assistant', 'system', 'tool']),
  author: z.string().min(1),
  time: z.string(),
  createdAt: z.number().finite().optional(),
  turnId: turnIdSchema,
  spokenStreamText: z.string().optional(),
  avatarLabel: z.string().optional(),
  avatarUrl: z.string().optional(),
  blocks: z.array(messageBlockSchema),
  actions: z.array(messageActionSchema).optional(),
  reaction: messageReactionSchema.optional(),
  status: z.enum(['sending', 'sent', 'failed', 'streaming']).optional(),
  sortKey: z.number().finite().optional(),
});

export const composerSubmitSchema = z.object({
  text: z.string(),
  requestId: z.string().optional(),
  submitMethod: z.enum(['enter', 'button']).optional(),
});

export const chatWindowPropsSchema = z.object({
  title: z.string().optional(),
  iconSrc: z.string().optional(),
  messages: z.array(chatMessageSchema).optional(),
  userName: z.string().trim().min(1).optional(),
  assistantName: z.string().trim().min(1).optional(),
  audioMessageTarget: z.string().optional(),
  // 宿主返回发送 Promise。zod 4 的同步包装器遇到 z.promise 输出会抛 async 错误，这里只同步检查 thenable。
  onComposerAudioMessage: hostCallback([z.object({
    requestId: z.string(), target: z.string(), audio: z.string(), sampleRateHz: z.number(),
  })], z.custom<Promise<unknown>>(value => typeof (value as PromiseLike<unknown> | null)?.then === 'function')).optional(),
  // 录音、试听或发送中为 true。迷你窗折叠后录音控件会卸载但草稿仍在，宿主据此判断，不能看 DOM。
  // 第二个参数是阶段（starting / recording / preview / sending / idle）：宿主据此只停掉占用麦克风的录音。
  onAudioMessageActiveChange: hostCallback([z.boolean(), z.string()]).optional(),
  // 喵能力有没有问话在等回话（按屏幕上还看得见的消息算）：聊天窗缩成小球时宿主据此给小球加角标。
  // 小球不归 React 画，最小化后紧凑界面也卸载了，所以由根组件上报，宿主不看 DOM。
  onNekoPowerAskWaitingChange: hostCallback([z.boolean()]).optional(),
  onMinimizedChatMessageChange: hostCallback([z.object({ key: z.string(), text: z.string() }).nullable()]).optional(),
  inputPlaceholder: z.string().optional(),
  sendButtonLabel: z.string().optional(),

  chatWindowAriaLabel: z.string().optional(),
  messageListAriaLabel: z.string().optional(),
  composerToolsAriaLabel: z.string().optional(),
  composerAttachments: z.array(composerAttachmentSchema).optional(),
  composerAttachmentsAriaLabel: z.string().optional(),
  importImageButtonLabel: z.string().optional(),
  screenshotButtonLabel: z.string().optional(),
  importImageButtonAriaLabel: z.string().optional(),
  screenshotButtonAriaLabel: z.string().optional(),
  removeAttachmentButtonAriaLabel: z.string().optional(),
  failedStatusLabel: z.string().optional(),
  inputHint: z.string().optional(),
  rollbackDraft: z.string().optional(),
  _rollbackKey: z.string().optional(),
  _avatarToolDeactivationKey: z.string().optional(),
  jukeboxButtonLabel: z.string().optional(),
  jukeboxButtonAriaLabel: z.string().optional(),
  avatarGeneratorButtonLabel: z.string().optional(),
  avatarGeneratorButtonAriaLabel: z.string().optional(),
  exportConversationButtonLabel: z.string().optional(),
  exportConversationButtonAriaLabel: z.string().optional(),
  composerHidden: z.boolean().optional(),
  goodbyeComposerHidden: z.boolean().optional(),
  composerDisabled: z.boolean().optional(),
  compactInputLocked: z.boolean().optional(),
  catLocalTextOnly: z.boolean().optional(),
  chatSurfaceMode: chatSurfaceModeSchema.optional(),
  // host 折叠取消序号：必须在 schema 里声明，否则 z.object().parse() 默认 strip 未知键、
  // App 永远只看到默认 0，重开立即复位的 useLayoutEffect 不会触发（Codex P2）。
  // 逻辑上是单调递增的非负整数计数（host 从 0 起 += 1），加 int/nonnegative 作边界防御
  // （CodeRabbit）；host 恒传合法值，约束不会触发拒绝。
  compactMinimizeCancelSeq: z.number().int().nonnegative().optional(),
  compactChatState: compactChatStateSchema.optional(),
  onCompactChatStateChange: hostCallback([compactChatStateSchema]).optional(),
  onCompactMinimizeRequest: hostCallback([]).optional(),
  translateEnabled: z.boolean().optional(),
  translateButtonLabel: z.string().optional(),
  translateButtonAriaLabel: z.string().optional(),
  galgameModeEnabled: z.boolean().optional(),
  galgameOptions: z.array(galgameOptionSchema).optional(),
  galgameOptionsLoading: z.boolean().optional(),
  galgameToggleButtonLabel: z.string().optional(),
  galgameToggleButtonAriaLabel: z.string().optional(),
  galgameLoadingLabel: z.string().optional(),
  theaterPresentation: theaterPresentationSchema.optional(),
  avatarToolMenuOpenRequest: avatarToolMenuOpenRequestSchema.optional(),
  compactToolFanOpenRequest: compactToolFanOpenRequestSchema.optional(),
  compactHistoryOpenRequest: compactHistoryOpenRequestSchema.optional(),
  compactToolWheelRotateRequest: compactToolWheelRotateRequestSchema.optional(),
  compactToolWheelIndexRequest: compactToolWheelIndexRequestSchema.optional(),
  onMessageAction: hostCallback([chatMessageSchema, messageActionSchema]).optional(),
  onComposerImportImage: hostCallback([]).optional(),
  // 宿主的 handleComposerScreenshot 结尾是 return handled（布尔）——PC 主进程按 F4 时
  // 走 resize-drag-and-api.js 暴露的 triggerComposerScreenshot 读这个返回值，决定要不要
  // 回落到旧的 Pet 截图路径，所以返回值不能去掉。声明成 z.void() 会让 zod 的校验壳在
  // 宿主函数跑完之后报返回值类型错误（zod 4 的 issue code 是 invalid_type），从聊天面板
  // 每点一次截图就往 window 抛一个未捕获错误（debug-health.js 的全局 error 计数会跟着涨）。
  onComposerScreenshot: hostCallback([], z.unknown()).optional(),
  onComposerRemoveAttachment: hostCallback([z.string()]).optional(),
  onComposerSubmit: hostCallback([composerSubmitSchema]).optional(),
  onAvatarInteraction: hostCallback([avatarInteractionPayloadSchema]).optional(),
  onAvatarToolStateChange: hostCallback([avatarToolStatePayloadSchema]).optional(),
  onJukeboxClick: hostCallback([]).optional(),
  onAvatarGeneratorClick: hostCallback([]).optional(),
  onExportConversationClick: hostCallback([]).optional(),
  onTranslateToggle: hostCallback([]).optional(),
  onGalgameModeToggle: hostCallback([]).optional(),
  onGalgameOptionSelect: hostCallback([galgameOptionSchema]).optional(),
  onTheaterSubmit: hostCallback([z.string()]).optional(),
  onTheaterSuggestedInputSelect: hostCallback([z.string()]).optional(),
  onTheaterEnd: hostCallback([]).optional(),
  visitBar: visitBarSchema.optional(),
  onVisitBarAction: hostCallback([z.string()]).optional(),
  // Generic ChoicePrompt（mini-game invite 等通用三选项框架）
  choicePrompt: choicePromptSchema.optional(),
  onChoiceSelect: hostCallback(
    // source 必须是固定枚举，与 ChoicePrompt['source'] 对齐——CodeRabbit 指出
    // 任意 z.string() 会让 zod 验证变松。
    [choiceOptionSchema, choicePromptSourceSchema],
  ).optional(),
  // 打开使魔详文（桥接至 AgentHUD.openPowerWindow，严禁走 openExternalUrl）。
  // 必须在 schema 显式声明，否则 z.object().parse() 会默认 strip 未知键。
  onOpenPowerDetail: hostCallback([powerDetailRefSchema]).optional(),
});

// Parsing the window used to be all-or-nothing: one malformed message or block
// made `parseChatWindowProps` throw, and because the host mounted the window by
// calling `.parse` before render there was no way to recover, so a single bad
// entry froze the whole chat until reload. Validate messages one by one and
// drop only the broken entries; every other field keeps the strict contract.
const chatWindowPropsWithoutMessagesSchema = chatWindowPropsSchema.omit({ messages: true });
const parsedWindowMessageCache = new WeakMap<object, ChatMessage>();
// A dropped message used to be re-repaired (and re-warned) every time the host
// rebuilt the window, because only successful parses were cached. Non-streaming
// message objects are immutable on the host side, so remember the ones that were
// already rejected: the sliding 50-message window shifts on every appended
// message, and without this the repair pass and its warning repeat on each shift.
const droppedWindowMessageCache = new WeakSet<object>();

function isStreamingWindowMessage(raw: unknown): boolean {
  return typeof raw === 'object' && raw !== null && (raw as { status?: unknown }).status === 'streaming';
}

function parseWindowMessage(raw: unknown, index: number, streaming: boolean): ChatMessage | null {
  const isObject = typeof raw === 'object' && raw !== null && !Array.isArray(raw);
  // A streaming message object is expected to change in place between chunks,
  // so it must be re-parsed instead of served from the identity cache.
  const cacheable = isObject && !streaming;
  if (cacheable) {
    if (droppedWindowMessageCache.has(raw as object)) return null;
    const cached = parsedWindowMessageCache.get(raw as object);
    if (cached) return cached;
  } else if (isObject) {
    // Discard any cached result from before the message started streaming.
    parsedWindowMessageCache.delete(raw as object);
    droppedWindowMessageCache.delete(raw as object);
  }

  const result = chatMessageSchema.safeParse(raw);
  if (result.success) {
    if (cacheable) parsedWindowMessageCache.set(raw as object, result.data);
    return result.data;
  }
  // The host does not validate message blocks, so one malformed block used to
  // make the window throw. Salvage partially valid messages (see
  // repairChatMessage below): keep the valid blocks/actions, drop bad optional
  // fields, and only drop the whole message when nothing readable is left.
  // Reports are deduplicated by content key, so a bad message that stays on
  // screen is logged once, not per render.
  const record = isObject ? raw as Record<string, unknown> : null;
  const repaired = record ? repairChatMessage(record) : null;
  if (repaired) {
    const validated = chatMessageSchema.safeParse(repaired.message);
    if (validated.success) {
      reportInvalidChatMessage(raw, index, result.error, {
        action: 'repaired',
        droppedBlocks: repaired.droppedBlocks,
        totalBlocks: repaired.totalBlocks,
        droppedActions: repaired.droppedActions,
        droppedFields: repaired.droppedFields,
      });
      if (cacheable) parsedWindowMessageCache.set(raw as object, validated.data);
      return validated.data;
    }
  }
  reportInvalidChatMessage(raw, index, result.error, { action: 'dropped_message' });
  if (cacheable) droppedWindowMessageCache.add(raw as object);
  return null;
}

// Reuse the unchanged prefix of settled messages instead of validating every
// message on each token. A streaming slot must be parsed again, including when
// the same object has just transitioned into or out of streaming.
//
// Slots stay aligned with the raw array (`message: null` marks a dropped entry),
// so a window that contains a permanently invalid message still reuses its
// prefix instead of re-validating every message on every streamed token.
type ParsedWindowSlot = { raw: unknown; message: ChatMessage | null; streaming: boolean };
let previousWindowSlots: ParsedWindowSlot[] | null = null;
let previousWindowMessages: ChatMessage[] | null = null;

function parseChatWindowMessages(rawMessages: unknown[]): ChatMessage[] {
  const previousSlots = previousWindowSlots;
  const sharedLength = previousSlots ? Math.min(previousSlots.length, rawMessages.length) : 0;
  let start = 0;
  while (start < sharedLength) {
    const slot = previousSlots![start];
    if (slot.raw !== rawMessages[start] || slot.streaming || isStreamingWindowMessage(slot.raw)) break;
    start += 1;
  }

  if (
    previousWindowMessages
    && previousSlots
    && start === rawMessages.length
    && rawMessages.length === previousSlots.length
  ) {
    // Nothing changed: keep the array identity so memoized consumers bail out.
    return previousWindowMessages;
  }

  const slots: ParsedWindowSlot[] = new Array(rawMessages.length);
  for (let index = 0; index < start; index += 1) slots[index] = previousSlots![index];

  let dropped = 0;
  for (let index = start; index < rawMessages.length; index += 1) {
    const raw = rawMessages[index];
    const streaming = isStreamingWindowMessage(raw);
    const previous = previousSlots?.[index];
    const wasKnownDropped = (previous?.raw === raw && previous?.message === null)
      || (typeof raw === 'object' && raw !== null && droppedWindowMessageCache.has(raw));
    const message = parseWindowMessage(raw, index, streaming);
    if (!message && !wasKnownDropped) dropped += 1;
    slots[index] = { raw, message, streaming };
  }

  const parsedMessages: ChatMessage[] = [];
  for (const slot of slots) {
    if (slot.message) parsedMessages.push(slot.message);
  }
  if (dropped > 0) {
    // Only fires when a newly seen entry is invalid: reused (already dropped)
    // slots do not re-report, so streaming cannot flood the console.
    console.warn(
      `[NekoChat] dropped ${dropped} invalid chat message(s) from the window; the rest of the window still renders`,
    );
  }
  previousWindowSlots = slots;
  previousWindowMessages = parsedMessages;
  return parsedMessages;
}

export type ChatMessageRole = z.infer<typeof chatMessageSchema>['role'];
export type MessageAction = z.infer<typeof messageActionSchema>;
export type TextBlock = z.infer<typeof textBlockSchema>;
export type PowerDetailRef = z.infer<typeof powerDetailRefSchema>;
export type TaskOutcomeBlock = z.infer<typeof taskOutcomeBlockSchema>;
export type ImageBlock = z.infer<typeof imageBlockSchema>;
export type LinkBlock = z.infer<typeof linkBlockSchema>;
export type StatusBlock = z.infer<typeof statusBlockSchema>;
export type ButtonGroupBlock = z.infer<typeof buttonGroupBlockSchema>;
export type TopicHintBlock = z.infer<typeof topicHintBlockSchema>;
export type ComposerAttachment = z.infer<typeof composerAttachmentSchema>;
export type ChatSurfaceMode = z.infer<typeof chatSurfaceModeSchema>;
export type CompactChatState = z.infer<typeof compactChatStateSchema>;
export type GalgameOption = z.infer<typeof galgameOptionSchema>;
export type TheaterPresentation = z.infer<typeof theaterPresentationSchema>;
export type ChoiceOption = z.infer<typeof choiceOptionSchema>;
export type ChoicePrompt = NonNullable<z.infer<typeof choicePromptSchema>>;
export type ChoicePromptSource = ChoicePrompt['source'];
export type VisitBar = NonNullable<z.infer<typeof visitBarSchema>>;
export type VisitBarAction = z.infer<typeof visitBarActionSchema>;
export type MessageBlock = z.infer<typeof messageBlockSchema>;
export type MessageReaction = z.infer<typeof messageReactionSchema>;
export type ChatMessage = z.infer<typeof chatMessageSchema>;
export type ComposerSubmitPayload = z.infer<typeof composerSubmitSchema>;
export type ChatWindowSchemaProps = z.infer<typeof chatWindowPropsSchema>;

export function hasProactiveRecommendationContent(block: Extract<MessageBlock, { type: 'proactive_recommendation' }>): boolean {
  if (block.category === 'chat') return false;
  if (block.category === 'vision' && !block.content.url && block.content.title.trim()) return true;
  try {
    const url = new URL(block.content.url);
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password;
  } catch {
    return false;
  }
}

// A directly delivered screen observation carries the turn's own spoken line,
// which the ordinary assistant bubble already shows. It never draws a bubble of
// its own; its exposure is reported from that bubble instead.
export function isDirectScreenObservation(block: MessageBlock): boolean {
  return block.type === 'proactive_recommendation' && !!block.directDelivery && block.category === 'vision'
    && !block.content.url && !!block.content.title.trim();
}

export function hasVisibleMessageContent(message: ChatMessage): boolean {
  return message.blocks.length === 0 || !!message.actions?.length || message.blocks.some(block =>
    block.type !== 'proactive_recommendation'
      || (hasProactiveRecommendationContent(block) && !isDirectScreenObservation(block)));
}

export function parseChatMessage(input: unknown): ChatMessage {
  return chatMessageSchema.parse(input);
}
const parsedCallbackCaches = new Map<string, WeakMap<object, unknown>>();

function stabilizeParsedCallbackIdentities(
  input: Record<string, unknown> | undefined,
  parsed: ChatWindowSchemaProps,
): ChatWindowSchemaProps {
  if (!input) return parsed;

  const parsedRecord = parsed as Record<string, unknown>;
  Object.entries(input).forEach(([key, rawValue]) => {
    const parsedValue = parsedRecord[key];
    if (typeof rawValue !== 'function' || typeof parsedValue !== 'function') return;

    let callbackCache = parsedCallbackCaches.get(key);
    if (!callbackCache) {
      callbackCache = new WeakMap<object, unknown>();
      parsedCallbackCaches.set(key, callbackCache);
    }

    const cachedCallback = callbackCache.get(rawValue);
    if (typeof cachedCallback === 'function') {
      parsedRecord[key] = cachedCallback;
      return;
    }

    // hostCallback / z.function() returns a new validating wrapper on every parse. Reuse that
    // wrapper for the same host callback so ordinary message renders do not
    // look like callback changes to React effects.
    callbackCache.set(rawValue, parsedValue);
  });

  return parsed;
}

export function parseChatWindowProps<T extends Record<string, unknown> | undefined>(input: T) {
  const rawInput = (input ?? {}) as Record<string, unknown>;
  let parsed: ChatWindowSchemaProps;
  if (Array.isArray(rawInput.messages)) {
    const { messages: rawMessages, ...rest } = rawInput;
    const parsedRest = chatWindowPropsWithoutMessagesSchema.parse(rest) as ChatWindowSchemaProps;
    parsed = { ...parsedRest, messages: parseChatWindowMessages(rawMessages) };
  } else {
    // A structurally wrong `messages` value (for example a string) is still a
    // host bug; only individual malformed entries are tolerated.
    parsed = chatWindowPropsSchema.parse(rawInput) as ChatWindowSchemaProps;
  }
  return stabilizeParsedCallbackIdentities(input, parsed);
}

// The host rebuilds message objects on every render, so remember what was
// reported: a bad message that stays on screen is logged once, not per render.
const reportedInvalidMessageKeys = new Set<string>();
const REPORTED_INVALID_MESSAGE_KEY_LIMIT = 500;

function issueSummary(error: z.ZodError) {
  return error.issues.slice(0, 5).map(issue => ({ code: issue.code, path: issue.path.slice(0, 3).map(String).join('.') }));
}

function reportInvalidChatMessage(raw: unknown, index: number, error: z.ZodError, detail: Record<string, unknown>) {
  const issues = issueSummary(error);
  const id = raw && typeof raw === 'object' ? (raw as { id?: unknown }).id : undefined;
  const identity = typeof id === 'string' && id ? `id:${id}` : `index:${index}`;
  const reportKey = `${identity}|${String(detail.action)}|${JSON.stringify(issues)}`;
  if (reportedInvalidMessageKeys.has(reportKey)) return;
  if (reportedInvalidMessageKeys.size >= REPORTED_INVALID_MESSAGE_KEY_LIMIT) reportedInvalidMessageKeys.clear();
  reportedInvalidMessageKeys.add(reportKey);
  // Structure only (index, counts, zod issue codes and paths), never message content.
  console.warn('[neko-chat] skipped invalid chat message data', { index, ...detail, issues });
}

// Optional message fields that can be dropped without losing what the user reads.
// turnId is left out on purpose: screen visibility hides assistant messages by
// turn, so dropping it could show a message that should stay hidden.
const DROPPABLE_OPTIONAL_MESSAGE_FIELDS = new Set([
  'createdAt', 'spokenStreamText', 'avatarLabel', 'avatarUrl', 'actions', 'reaction', 'status', 'sortKey',
]);

type RepairedChatMessage = {
  message: Record<string, unknown>;
  droppedBlocks: number;
  totalBlocks: number;
  droppedActions: number;
  droppedFields: number;
};

function repairChatMessage(record: Record<string, unknown>): RepairedChatMessage | null {
  const repaired: Record<string, unknown> = { ...record };
  let droppedBlocks = 0;
  let droppedActions = 0;
  if (Array.isArray(record.blocks)) {
    const validBlocks = record.blocks.filter(block => messageBlockSchema.safeParse(block).success);
    droppedBlocks = record.blocks.length - validBlocks.length;
    repaired.blocks = validBlocks;
  }
  if (Array.isArray(record.actions)) {
    const validActions = record.actions.filter(action => messageActionSchema.safeParse(action).success);
    droppedActions = record.actions.length - validActions.length;
    repaired.actions = validActions;
  }
  let droppedFields = 0;
  const first = chatMessageSchema.safeParse(repaired);
  if (!first.success) {
    const badFields = new Set(first.error.issues.map(issue => String(issue.path[0])));
    for (const field of badFields) {
      if (!DROPPABLE_OPTIONAL_MESSAGE_FIELDS.has(field)) return null;
      delete repaired[field];
      droppedFields += 1;
    }
    if (!chatMessageSchema.safeParse(repaired).success) return null;
  }
  // A message whose every block was invalid would render as an empty bubble;
  // keep it only when it still has actions to show. System bubbles do not
  // render message actions, so they are never kept on actions alone.
  const blocks = repaired.blocks as unknown[];
  const actions = repaired.actions as unknown[] | undefined;
  if (droppedBlocks > 0 && blocks.length === 0 && (!actions?.length || repaired.role === 'system')) return null;
  return {
    message: repaired,
    droppedBlocks,
    totalBlocks: blocks.length + droppedBlocks,
    droppedActions,
    droppedFields,
  };
}

export function dropInvalidChatMessageParts(messages: unknown[]): unknown[] {
  const kept: unknown[] = [];
  messages.forEach((raw, index) => {
    const whole = chatMessageSchema.safeParse(raw);
    if (whole.success) {
      kept.push(raw);
      return;
    }
    const record = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw as Record<string, unknown> : null;
    const repaired = record ? repairChatMessage(record) : null;
    if (repaired) {
      reportInvalidChatMessage(raw, index, whole.error, {
        action: 'repaired',
        droppedBlocks: repaired.droppedBlocks,
        totalBlocks: repaired.totalBlocks,
        droppedActions: repaired.droppedActions,
        droppedFields: repaired.droppedFields,
      });
      kept.push(repaired.message);
      return;
    }
    reportInvalidChatMessage(raw, index, whole.error, { action: 'dropped_message' });
  });
  return kept;
}

/**
 * Mount-time entry point: never let validation abort the very first render.
 * Message-level problems are already dropped inside `parseChatWindowProps`;
 * if any other field is invalid, fall back to the raw props so the error
 * boundary (or the components themselves) can show something instead of a
 * permanently blank window.
 */
export function safeParseChatWindowProps<T extends Record<string, unknown> | undefined>(
  input: T,
): ChatWindowSchemaProps {
  try {
    return parseChatWindowProps(input);
  } catch (error) {
    console.error(
      '[NekoChat] chat window props failed validation; rendering the raw props so the window is not blank',
      error,
    );
    // Returning the raw props wholesale would also skip the per-message
    // validation, so a malformed block would reach the renderer and throw there
    // instead — that is the failure this function exists to prevent.
    const raw = (input ?? {}) as Record<string, unknown>;
    const fallback: Record<string, unknown> = { ...raw };
    if (Array.isArray(raw.messages)) {
      try {
        fallback.messages = parseChatWindowMessages(raw.messages);
      } catch {
        // Keep the raw array; the error boundary still owns this case.
      }
    }
    return fallback as unknown as ChatWindowSchemaProps;
  }
}
