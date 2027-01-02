import { z } from 'zod';
import { VALID_CHAT_SURFACE_MODES, VALID_COMPACT_CHAT_STATES } from '@neko/shared-contracts/chat-surface-protocol';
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

const stickerBlockSchema = z.object({
  type: z.literal('sticker'),
  stickerId: z.string().min(1),
  url: z.string().min(1),
  label: z.string().optional(),
  description: z.string().optional(),
  animated: z.boolean().optional(),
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
const chatSurfaceModeSchema = z.enum(VALID_CHAT_SURFACE_MODES);
const compactChatStateSchema = z.enum(VALID_COMPACT_CHAT_STATES);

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
const storyNodeSchema = z.enum(['root', 'A', 'B', 'AA', 'AB', 'BA', 'BB']);
const storyTurnSchema = z.number().int().positive().optional();

const choiceOptionSchema = z.object({
  choice: z.string().min(1),  // wire id (accept/decline/later/...)
  label: z.string().min(1),   // 显示文本
  sessionId: z.string().min(1).optional(),
  storyNode: storyNodeSchema.optional(),
  storyTurn: storyTurnSchema,
});

const choicePromptSourceSchema = z.enum(['galgame', 'mini_game_invite', 'new_user_icebreaker']);

const choicePromptSchema = z.object({
  source: choicePromptSourceSchema,
  day1SeatHint: z.enum(['seat', 'reply', 'hide']).optional(),
  seatStage: z.enum(['question', 'waiting']).optional(),
  story: z.object({
    day: z.number().int().min(1).max(15),
    node: storyNodeSchema,
    line: z.string().max(2048),
    mode: z.enum(['open', 'one', 'fold']),
    ending: z.boolean().optional(),
    turn: storyTurnSchema,
  }).optional(),
  options: z.array(choiceOptionSchema),
  sessionId: z.string().optional(),
  gameType: z.string().optional(),
}).refine(prompt => prompt.story?.ending
  ? prompt.source === 'new_user_icebreaker' && prompt.sessionId?.startsWith('icebreaker-yui15-') &&
    prompt.seatStage === 'waiting' && !!prompt.story.line.trim() && prompt.options.length === 0
  : prompt.options.length > 0).nullable();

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

const compactToolDrawerOpenRequestSchema = z.object({
  id: z.string().min(1),
  open: z.boolean(),
  reason: z.string().optional(),
}).nullable();

const compactHistoryOpenRequestSchema = z.object({
  id: z.string().min(1),
  open: z.boolean(),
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
  page: z.enum(['commission', 'familiar', 'plugin']),
  commission: z.string().min(1).optional(),
  familiar: z.string().min(1).optional(),
  plugin: z.string().min(1).optional(),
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
  z.object({ type: z.literal('video'), url: z.string().regex(/^\/media\/video\/[a-f0-9]{64}$/) }),
  stickerBlockSchema,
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

export const stickerBatchSubmitSchema = z.object({
  requestId: z.string().min(1),
  messageId: z.string().min(1),
  visitMode: z.boolean().optional(),
  items: z.array(z.object({
    id: z.string().min(1),
    url: z.string().min(1),
    label: z.string().optional(),
    description: z.string().optional(),
    animated: z.boolean().optional(),
  })).min(1).max(16),
});

export const stickerOptimisticUpdateSchema = z.object({
  requestId: z.string().min(1),
  messageId: z.string().min(1),
  visitMode: z.boolean().optional(),
  queuedWhileSpeaking: z.boolean().optional(),
  items: z.array(z.object({
    id: z.string().min(1),
    url: z.string().min(1),
    label: z.string().optional(),
    description: z.string().optional(),
    animated: z.boolean().optional(),
  })).min(1).max(16),
});

export const composerSubmitSchema = z.object({
  text: z.string(),
  requestId: z.string().optional(),
  submitMethod: z.enum(['enter', 'button']).optional(),
  sessionId: z.string().min(1).optional(),
  storyNode: storyNodeSchema.optional(),
  storyTurn: storyTurnSchema,
  storyEnding: z.boolean().optional(),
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
  onCompactMinimizeRequest: hostCallback([], z.union([z.boolean(), z.void()])).optional(),
  // 小球换回条时，宿主把小球钉在原地（视口里的中心 x / y）；条从这颗球开始放线，画好第一帧后回调宿主拿掉它。
  // seq 每次展开递增：同一处位置再展开一次也认得出是新的一次。
  compactUnfoldFrom: z.object({ x: z.number(), y: z.number(), seq: z.number() }).nullable().optional(),
  onCompactUnfoldPainted: hostCallback([]).optional(),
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
  compactToolDrawerOpenRequest: compactToolDrawerOpenRequestSchema.optional(),
  // Previous hosts and desktop preloads use this legacy spelling.
  compactToolFanOpenRequest: compactToolDrawerOpenRequestSchema.optional(),
  compactHistoryOpenRequest: compactHistoryOpenRequestSchema.optional(),
  onMessageAction: hostCallback([chatMessageSchema, messageActionSchema]).optional(),
  onComposerImportImage: hostCallback([]).optional(),
  // 宿主的 handleComposerScreenshot 结尾是 return handled（布尔）——PC 主进程按 F4 时
  // 走 resize-drag-and-api.js 暴露的 triggerComposerScreenshot 读这个返回值，决定要不要
  // 回落到旧的 Pet 截图路径，所以返回值不能去掉。声明成 z.void() 会让 zod 的校验壳在
  // 宿主函数跑完之后报返回值类型错误（zod 4 的 issue code 是 invalid_type），从聊天面板
  // 每点一次截图就往 window 抛一个未捕获错误（debug-health.js 的全局 error 计数会跟着涨）。
  onComposerScreenshot: hostCallback([], z.unknown()).optional(),
  onComposerRemoveAttachment: hostCallback([z.string()]).optional(),
  // 宿主把发送结果交回来：false（或兑现为 false 的 Promise）表示没发出去
  onComposerSubmit: hostCallback([composerSubmitSchema], z.unknown()).optional(),
  onAvatarInteraction: hostCallback([avatarInteractionPayloadSchema]).optional(),
  onAvatarToolStateChange: hostCallback([avatarToolStatePayloadSchema]).optional(),
  onJukeboxClick: hostCallback([]).optional(),
  onAvatarGeneratorClick: hostCallback([]).optional(),
  onExportConversationClick: hostCallback([]).optional(),
  onTranslateToggle: hostCallback([]).optional(),
  onGalgameModeToggle: hostCallback([]).optional(),
  // 和 onComposerSubmit 一样：宿主把这句发没发出去交回来
  onGalgameOptionSelect: hostCallback([galgameOptionSchema], z.unknown()).optional(),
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
  onMiniGameLaunch: hostCallback([z.enum(['soccer', 'badminton', 'air_basketball', 'drawing_guess'])]).optional(),
  onWatchTogetherLaunch: hostCallback([z.object({
    mode: z.enum(['open', 'prepare', 'discover']),
    url: z.string().optional(),
    topic: z.string().optional(),
  })]).optional(),
  onStickerOptimisticUpdate: hostCallback([stickerOptimisticUpdateSchema]).optional(),
  onStickerOptimisticDiscard: hostCallback([z.string()]).optional(),
  onStickerBatchSubmit: hostCallback([stickerBatchSubmitSchema], z.unknown()).optional(),
});

export type MiniGameLaunchType = 'soccer' | 'badminton' | 'air_basketball' | 'drawing_guess';
export type WatchTogetherLaunchRequest = {
  mode: 'open' | 'prepare' | 'discover';
  url?: string;
  topic?: string;
};

export type ChatMessageRole = z.infer<typeof chatMessageSchema>['role'];
export type MessageAction = z.infer<typeof messageActionSchema>;
export type TextBlock = z.infer<typeof textBlockSchema>;
export type PowerDetailRef = z.infer<typeof powerDetailRefSchema>;
export type TaskOutcomeBlock = z.infer<typeof taskOutcomeBlockSchema>;
export type ImageBlock = z.infer<typeof imageBlockSchema>;
export type StickerBlock = z.infer<typeof stickerBlockSchema>;
export type StickerBatchSubmitPayload = z.infer<typeof stickerBatchSubmitSchema>;
export type StickerOptimisticUpdatePayload = z.infer<typeof stickerOptimisticUpdateSchema>;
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
export const chatWindowNonMessagePropsSchema = chatWindowPropsSchema.omit({ messages: true });
export type ChatWindowNonMessageSchemaProps = z.infer<typeof chatWindowNonMessagePropsSchema>;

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

export function isStickerOnlyMessage(message: ChatMessage): boolean {
  return message.blocks.length > 0 && message.blocks.every(block => block.type === 'sticker');
}

export function hasVisibleMessageContent(message: ChatMessage): boolean {
  return !!message.actions?.length || message.blocks.some(block =>
    block.type !== 'proactive_recommendation'
      || (hasProactiveRecommendationContent(block) && !isDirectScreenObservation(block)));
}

export function parseChatMessage(input: unknown): ChatMessage {
  return chatMessageSchema.parse(input);
}
const parsedCallbackCaches = new Map<string, WeakMap<object, unknown>>();

export function stabilizeParsedCallbackIdentities<T extends Record<string, unknown>>(
  input: Record<string, unknown> | undefined,
  parsed: T,
): T {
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

export function parseChatWindowNonMessageProps<T extends Record<string, unknown> | undefined>(
  input: T,
): ChatWindowNonMessageSchemaProps {
  const source: Record<string, unknown> = input ?? {};
  const parsed = chatWindowNonMessagePropsSchema.parse(source) as ChatWindowNonMessageSchemaProps;
  return stabilizeParsedCallbackIdentities(input, parsed);
}

export function parseChatWindowProps<T extends Record<string, unknown> | undefined>(input: T) {
  const source: Record<string, unknown> = input ?? {};
  // Fast path: valid props are parsed exactly once, as before.
  const result = chatWindowPropsSchema.safeParse(source);
  if (result.success) {
    return stabilizeParsedCallbackIdentities(input, result.data as ChatWindowSchemaProps);
  }
  // The host does not validate message blocks, so one malformed block used to
  // make every later render throw until the message scrolled out. Drop the
  // invalid blocks and optional fields (or the whole message when nothing
  // valid is left) and parse again. Anything else that is invalid still
  // throws, as before. This slower path only runs while a bad message is in
  // the list, which MAX_MESSAGES bounds.
  const repaired = Array.isArray(source.messages)
    ? { ...source, messages: dropInvalidChatMessageParts(source.messages) }
    : source;
  const parsed = chatWindowPropsSchema.parse(repaired) as ChatWindowSchemaProps;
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
  parsed: ChatMessage;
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
  let parsed = chatMessageSchema.safeParse(repaired);
  if (!parsed.success) {
    const badFields = new Set(parsed.error.issues.map(issue => String(issue.path[0])));
    for (const field of badFields) {
      if (!DROPPABLE_OPTIONAL_MESSAGE_FIELDS.has(field)) return null;
      delete repaired[field];
      droppedFields += 1;
    }
    parsed = chatMessageSchema.safeParse(repaired);
    if (!parsed.success) return null;
  }
  // A message whose every block was invalid would render as an empty bubble;
  // keep it only when it still has actions to show. System bubbles do not
  // render message actions, so they are never kept on actions alone.
  const blocks = parsed.data.blocks;
  const actions = parsed.data.actions;
  if (droppedBlocks > 0 && blocks.length === 0 && (!actions?.length || parsed.data.role === 'system')) return null;
  return {
    message: repaired,
    parsed: parsed.data,
    droppedBlocks,
    totalBlocks: blocks.length + droppedBlocks,
    droppedActions,
    droppedFields,
  };
}

export function validateAndRepairMessage(raw: unknown, index = 0): ChatMessage | null {
  const whole = chatMessageSchema.safeParse(raw);
  if (whole.success) {
    return whole.data;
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
    return repaired.parsed;
  }
  reportInvalidChatMessage(raw, index, whole.error, { action: 'dropped_message' });
  return null;
}

export function dropInvalidChatMessageParts(messages: unknown[]): ChatMessage[] {
  const kept: ChatMessage[] = [];
  messages.forEach((raw, index) => {
    const validated = validateAndRepairMessage(raw, index);
    if (validated) kept.push(validated);
  });
  return kept;
}
