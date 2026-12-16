import {
  chatWindowNonMessagePropsSchema,
  chatWindowPropsSchema,
  parseChatWindowNonMessageProps,
  stabilizeParsedCallbackIdentities,
  validateAndRepairMessage,
  type ChatMessage,
  type ChatSurfaceMode,
  type ChatWindowNonMessageSchemaProps,
  type CompactChatState,
  type ComposerAttachment,
  type GalgameOption,
  type TheaterPresentation,
} from './message-schema';

export interface ChatCaptionSlice {
  turnId: string | null;
  segmentId: string | null;
  text: string;
  isEnded: boolean;
}

export interface ChatSurfaceSlice {
  chatSurfaceMode?: ChatSurfaceMode;
  compactChatState?: CompactChatState;
  compactMinimizeCancelSeq?: number;
  compactUnfoldFrom?: ChatWindowNonMessageSchemaProps['compactUnfoldFrom'];
  compactInputLocked?: boolean;
  catLocalTextOnly?: boolean;
}

export interface ChatComposerSlice {
  composerHidden?: boolean;
  goodbyeComposerHidden?: boolean;
  composerDisabled?: boolean;
  composerAttachments?: readonly ComposerAttachment[];
  inputPlaceholder?: string;
  inputHint?: string;
  audioMessageTarget?: string;
  rollbackDraft?: string;
  _rollbackKey?: string;
  _avatarToolDeactivationKey?: string;
}

export interface AvatarToolRequestSlice {
  avatarToolMenuOpenRequest?: ChatWindowNonMessageSchemaProps['avatarToolMenuOpenRequest'];
  compactToolFanOpenRequest?: ChatWindowNonMessageSchemaProps['compactToolFanOpenRequest'];
  compactHistoryOpenRequest?: ChatWindowNonMessageSchemaProps['compactHistoryOpenRequest'];
  compactToolWheelRotateRequest?: ChatWindowNonMessageSchemaProps['compactToolWheelRotateRequest'];
  compactToolWheelIndexRequest?: ChatWindowNonMessageSchemaProps['compactToolWheelIndexRequest'];
}

export interface ChatExtensionsSlice {
  translateEnabled?: boolean;
  galgameModeEnabled?: boolean;
  galgameOptions?: readonly GalgameOption[];
  galgameOptionsLoading?: boolean;
  choicePrompt?: ChatWindowNonMessageSchemaProps['choicePrompt'];
  theaterPresentation?: TheaterPresentation;
  visitBar?: ChatWindowNonMessageSchemaProps['visitBar'];
  avatarToolRequests: AvatarToolRequestSlice;
}

export interface ChatChromeLabelsSlice {
  title?: string;
  iconSrc?: string;
  userName?: string;
  assistantName?: string;
  sendButtonLabel?: string;
  chatWindowAriaLabel?: string;
  messageListAriaLabel?: string;
  composerToolsAriaLabel?: string;
  composerAttachmentsAriaLabel?: string;
  importImageButtonLabel?: string;
  screenshotButtonLabel?: string;
  importImageButtonAriaLabel?: string;
  screenshotButtonAriaLabel?: string;
  removeAttachmentButtonAriaLabel?: string;
  failedStatusLabel?: string;
  jukeboxButtonLabel?: string;
  jukeboxButtonAriaLabel?: string;
  avatarGeneratorButtonLabel?: string;
  avatarGeneratorButtonAriaLabel?: string;
  exportConversationButtonLabel?: string;
  exportConversationButtonAriaLabel?: string;
  translateButtonLabel?: string;
  translateButtonAriaLabel?: string;
  galgameToggleButtonLabel?: string;
  galgameToggleButtonAriaLabel?: string;
  galgameLoadingLabel?: string;
}

export interface ChatWindowHandlers {
  onComposerAudioMessage?: ChatWindowNonMessageSchemaProps['onComposerAudioMessage'];
  onAudioMessageActiveChange?: ChatWindowNonMessageSchemaProps['onAudioMessageActiveChange'];
  onNekoPowerAskWaitingChange?: ChatWindowNonMessageSchemaProps['onNekoPowerAskWaitingChange'];
  onMinimizedChatMessageChange?: ChatWindowNonMessageSchemaProps['onMinimizedChatMessageChange'];
  onCompactChatStateChange?: ChatWindowNonMessageSchemaProps['onCompactChatStateChange'];
  onCompactMinimizeRequest?: ChatWindowNonMessageSchemaProps['onCompactMinimizeRequest'];
  onCompactUnfoldPainted?: ChatWindowNonMessageSchemaProps['onCompactUnfoldPainted'];
  onMessageAction?: ChatWindowNonMessageSchemaProps['onMessageAction'];
  onComposerImportImage?: ChatWindowNonMessageSchemaProps['onComposerImportImage'];
  onComposerScreenshot?: ChatWindowNonMessageSchemaProps['onComposerScreenshot'];
  onComposerRemoveAttachment?: ChatWindowNonMessageSchemaProps['onComposerRemoveAttachment'];
  onComposerSubmit?: ChatWindowNonMessageSchemaProps['onComposerSubmit'];
  onAvatarInteraction?: ChatWindowNonMessageSchemaProps['onAvatarInteraction'];
  onAvatarToolStateChange?: ChatWindowNonMessageSchemaProps['onAvatarToolStateChange'];
  onJukeboxClick?: ChatWindowNonMessageSchemaProps['onJukeboxClick'];
  onAvatarGeneratorClick?: ChatWindowNonMessageSchemaProps['onAvatarGeneratorClick'];
  onExportConversationClick?: ChatWindowNonMessageSchemaProps['onExportConversationClick'];
  onTranslateToggle?: ChatWindowNonMessageSchemaProps['onTranslateToggle'];
  onGalgameModeToggle?: ChatWindowNonMessageSchemaProps['onGalgameModeToggle'];
  onGalgameOptionSelect?: ChatWindowNonMessageSchemaProps['onGalgameOptionSelect'];
  onTheaterSubmit?: ChatWindowNonMessageSchemaProps['onTheaterSubmit'];
  onTheaterSuggestedInputSelect?: ChatWindowNonMessageSchemaProps['onTheaterSuggestedInputSelect'];
  onTheaterEnd?: ChatWindowNonMessageSchemaProps['onTheaterEnd'];
  onVisitBarAction?: ChatWindowNonMessageSchemaProps['onVisitBarAction'];
  onChoiceSelect?: ChatWindowNonMessageSchemaProps['onChoiceSelect'];
  onOpenPowerDetail?: ChatWindowNonMessageSchemaProps['onOpenPowerDetail'];
  onMiniGameLaunch?: ChatWindowNonMessageSchemaProps['onMiniGameLaunch'];
  onWatchTogetherLaunch?: ChatWindowNonMessageSchemaProps['onWatchTogetherLaunch'];
  onStickerOptimisticUpdate?: ChatWindowNonMessageSchemaProps['onStickerOptimisticUpdate'];
  onStickerOptimisticDiscard?: ChatWindowNonMessageSchemaProps['onStickerOptimisticDiscard'];
  onStickerBatchSubmit?: ChatWindowNonMessageSchemaProps['onStickerBatchSubmit'];
}

// Compile-time guard: every key on chatWindowNonMessagePropsSchema must map to
// exactly one slice above so adding a new schema prop can never be silently dropped.
type FlatNonMessageSliceKeys =
  | keyof ChatSurfaceSlice
  | keyof ChatComposerSlice
  | keyof Omit<ChatExtensionsSlice, 'avatarToolRequests'>
  | keyof AvatarToolRequestSlice
  | keyof ChatChromeLabelsSlice
  | keyof ChatWindowHandlers;
type MissingSchemaPropKeys = Exclude<keyof ChatWindowNonMessageSchemaProps, FlatNonMessageSliceKeys>;
type ExtraStorePropKeys = Exclude<FlatNonMessageSliceKeys, keyof ChatWindowNonMessageSchemaProps>;
const _schemaSliceCoverageGuard: [MissingSchemaPropKeys, ExtraStorePropKeys] extends [never, never] ? true : never = true;
void _schemaSliceCoverageGuard;

export type ChatExtensionsPatch = Partial<Omit<ChatExtensionsSlice, 'avatarToolRequests'>> & {
  avatarToolRequests?: Partial<AvatarToolRequestSlice>;
};

export interface ChatStoreSlices {
  /** High-frequency message list: every entry is validated at the ingress boundary. */
  messages: readonly ChatMessage[];
  /**
   * Lightweight streaming caption slice reserved for upcoming host/pipeline
   * caption migration (1B-A3a). CompactChatApp currently continues reading
   * legacy window caption events and streaming message fallback until wired.
   */
  caption: ChatCaptionSlice | null;
  /** Surface and layout mode slice projected from host shell state. */
  surface: ChatSurfaceSlice;
  /** Composer controls, draft rollback, and pending attachments. */
  composer: ChatComposerSlice;
  /** Interactive extensions (GalGame, ChoicePrompt, Theater, VisitBar, tool requests). */
  extensions: ChatExtensionsSlice;
  /** Static / low-frequency display labels and participant identities. */
  chrome: ChatChromeLabelsSlice;
  /** Stable host callbacks wrapped with schema boundary validation. */
  handlers: ChatWindowHandlers;
}

export interface ChatStore {
  getSnapshot(): ChatStoreSlices;
  subscribeSlice<T>(
    selector: (slices: ChatStoreSlices) => T,
    listener: () => void,
    isEqual?: (a: T, b: T) => boolean,
  ): () => void;
  getErrorResetSeq(): number;
  subscribeErrorReset(listener: () => void): () => void;
  appendMessage(raw: unknown): ChatMessage | null;
  patchMessage(id: string, patch: Record<string, unknown>): ChatMessage | null;
  removeMessages(ids: readonly string[]): void;
  replaceMessages(rawList: readonly unknown[]): void;
  setCaption(caption: ChatCaptionSlice | null): void;
  patchSurface(patch: Partial<ChatSurfaceSlice>): void;
  patchComposer(patch: Partial<ChatComposerSlice>): void;
  patchExtensions(patch: ChatExtensionsPatch): void;
  patchChrome(patch: Partial<ChatChromeLabelsSlice>): void;
  setHandlers(handlers: Partial<ChatWindowHandlers>): void;
  ingestLegacyProps(rawProps: Record<string, unknown> | undefined): void;
  dispose(): void;
  getSubscriberCount(): number;
}

const SURFACE_KEYS = [
  'chatSurfaceMode',
  'compactChatState',
  'compactMinimizeCancelSeq',
  'compactUnfoldFrom',
  'compactInputLocked',
  'catLocalTextOnly',
] as const satisfies readonly (keyof ChatSurfaceSlice)[];

const COMPOSER_KEYS = [
  'composerHidden',
  'goodbyeComposerHidden',
  'composerDisabled',
  'composerAttachments',
  'inputPlaceholder',
  'inputHint',
  'audioMessageTarget',
  'rollbackDraft',
  '_rollbackKey',
  '_avatarToolDeactivationKey',
] as const satisfies readonly (keyof ChatComposerSlice)[];

const AVATAR_TOOL_REQUEST_KEYS = [
  'avatarToolMenuOpenRequest',
  'compactToolFanOpenRequest',
  'compactHistoryOpenRequest',
  'compactToolWheelRotateRequest',
  'compactToolWheelIndexRequest',
] as const satisfies readonly (keyof AvatarToolRequestSlice)[];

const EXTENSION_TOP_KEYS = [
  'translateEnabled',
  'galgameModeEnabled',
  'galgameOptions',
  'galgameOptionsLoading',
  'choicePrompt',
  'theaterPresentation',
  'visitBar',
] as const satisfies readonly (keyof Omit<ChatExtensionsSlice, 'avatarToolRequests'>)[];

const CHROME_KEYS = [
  'title',
  'iconSrc',
  'userName',
  'assistantName',
  'sendButtonLabel',
  'chatWindowAriaLabel',
  'messageListAriaLabel',
  'composerToolsAriaLabel',
  'composerAttachmentsAriaLabel',
  'importImageButtonLabel',
  'screenshotButtonLabel',
  'importImageButtonAriaLabel',
  'screenshotButtonAriaLabel',
  'removeAttachmentButtonAriaLabel',
  'failedStatusLabel',
  'jukeboxButtonLabel',
  'jukeboxButtonAriaLabel',
  'avatarGeneratorButtonLabel',
  'avatarGeneratorButtonAriaLabel',
  'exportConversationButtonLabel',
  'exportConversationButtonAriaLabel',
  'translateButtonLabel',
  'translateButtonAriaLabel',
  'galgameToggleButtonLabel',
  'galgameToggleButtonAriaLabel',
  'galgameLoadingLabel',
] as const satisfies readonly (keyof ChatChromeLabelsSlice)[];

const HANDLER_KEYS = [
  'onComposerAudioMessage',
  'onAudioMessageActiveChange',
  'onNekoPowerAskWaitingChange',
  'onMinimizedChatMessageChange',
  'onCompactChatStateChange',
  'onCompactMinimizeRequest',
  'onCompactUnfoldPainted',
  'onMessageAction',
  'onComposerImportImage',
  'onComposerScreenshot',
  'onComposerRemoveAttachment',
  'onComposerSubmit',
  'onAvatarInteraction',
  'onAvatarToolStateChange',
  'onJukeboxClick',
  'onAvatarGeneratorClick',
  'onExportConversationClick',
  'onTranslateToggle',
  'onGalgameModeToggle',
  'onGalgameOptionSelect',
  'onTheaterSubmit',
  'onTheaterSuggestedInputSelect',
  'onTheaterEnd',
  'onVisitBarAction',
  'onChoiceSelect',
  'onOpenPowerDetail',
  'onMiniGameLaunch',
  'onWatchTogetherLaunch',
  'onStickerOptimisticUpdate',
  'onStickerOptimisticDiscard',
  'onStickerBatchSubmit',
] as const satisfies readonly (keyof ChatWindowHandlers)[];

type HasDuplicate<T extends readonly unknown[]> =
  T extends readonly [infer Head, ...infer Tail]
    ? Head extends Tail[number]
      ? true
      : HasDuplicate<Tail>
    : false;

type ProjectedSchemaKeys =
  | (typeof SURFACE_KEYS)[number]
  | (typeof COMPOSER_KEYS)[number]
  | (typeof AVATAR_TOOL_REQUEST_KEYS)[number]
  | (typeof EXTENSION_TOP_KEYS)[number]
  | (typeof CHROME_KEYS)[number]
  | (typeof HANDLER_KEYS)[number];
type MissingProjectedKeys = Exclude<keyof ChatWindowNonMessageSchemaProps, ProjectedSchemaKeys>;
type ExtraProjectedKeys = Exclude<ProjectedSchemaKeys, keyof ChatWindowNonMessageSchemaProps>;
const _runtimeKeyProjectionGuard: [MissingProjectedKeys, ExtraProjectedKeys] extends [never, never] ? true : never = true;
void _runtimeKeyProjectionGuard;

const _noDuplicateKeyListsGuard: [
  HasDuplicate<typeof SURFACE_KEYS>,
  HasDuplicate<typeof COMPOSER_KEYS>,
  HasDuplicate<typeof AVATAR_TOOL_REQUEST_KEYS>,
  HasDuplicate<typeof EXTENSION_TOP_KEYS>,
  HasDuplicate<typeof CHROME_KEYS>,
  HasDuplicate<typeof HANDLER_KEYS>,
] extends [false, false, false, false, false, false] ? true : never = true;
void _noDuplicateKeyListsGuard;

function makePickMask<const K extends readonly (keyof ChatWindowNonMessageSchemaProps)[]>(
  keys: K,
): Record<K[number], true> {
  const mask = {} as Record<K[number], true>;
  for (let i = 0; i < keys.length; i += 1) {
    const key: K[number] = keys[i];
    mask[key] = true;
  }
  return mask;
}

const surfaceSliceSchema = chatWindowNonMessagePropsSchema.pick(makePickMask(SURFACE_KEYS));
const composerSliceSchema = chatWindowNonMessagePropsSchema.pick(makePickMask(COMPOSER_KEYS));
const avatarToolRequestsSchema = chatWindowNonMessagePropsSchema.pick(makePickMask(AVATAR_TOOL_REQUEST_KEYS));
const extensionTopSliceSchema = chatWindowNonMessagePropsSchema.pick(makePickMask(EXTENSION_TOP_KEYS));
const chromeSliceSchema = chatWindowNonMessagePropsSchema.pick(makePickMask(CHROME_KEYS));
const handlersSliceSchema = chatWindowNonMessagePropsSchema.pick(makePickMask(HANDLER_KEYS));

const EMPTY_MESSAGES: readonly ChatMessage[] = Object.freeze([]);
const EMPTY_SURFACE: ChatSurfaceSlice = Object.freeze({});
const EMPTY_COMPOSER: ChatComposerSlice = Object.freeze({});
const EMPTY_AVATAR_TOOL_REQUESTS: AvatarToolRequestSlice = Object.freeze({});
const EMPTY_EXTENSIONS: ChatExtensionsSlice = Object.freeze({
  avatarToolRequests: EMPTY_AVATAR_TOOL_REQUESTS,
});
const EMPTY_CHROME: ChatChromeLabelsSlice = Object.freeze({});
const EMPTY_HANDLERS: ChatWindowHandlers = Object.freeze({});

const UNSNAPSHOTABLE = Symbol('unsnapshotable');

interface CachedValidatedMessage {
  rawSnapshot: unknown;
  validated: ChatMessage | null;
}

function cloneSnapshotValue(value: unknown, depth: number, seen: WeakSet<object>): unknown {
  if (value === null || typeof value !== 'object') {
    return value;
  }
  if (depth > 8 || seen.has(value)) {
    return UNSNAPSHOTABLE;
  }
  seen.add(value);
  try {
    if (Array.isArray(value)) {
      const cloned = new Array<unknown>(value.length);
      for (let i = 0; i < value.length; i += 1) {
        const item = cloneSnapshotValue(value[i], depth + 1, seen);
        if (item === UNSNAPSHOTABLE) return UNSNAPSHOTABLE;
        cloned[i] = item;
      }
      return cloned;
    }
    const proto = Object.getPrototypeOf(value);
    if (proto !== Object.prototype && proto !== null) {
      return UNSNAPSHOTABLE;
    }
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record);
    const cloned: Record<string, unknown> = {};
    for (let i = 0; i < keys.length; i += 1) {
      const key = keys[i];
      const item = cloneSnapshotValue(record[key], depth + 1, seen);
      if (item === UNSNAPSHOTABLE) return UNSNAPSHOTABLE;
      cloned[key] = item;
    }
    return cloned;
  } finally {
    seen.delete(value);
  }
}

function captureMessageSnapshot(raw: Record<string, unknown>): unknown {
  return cloneSnapshotValue(raw, 0, new WeakSet<object>());
}

function matchesMessageSnapshot(raw: Record<string, unknown>, rawSnapshot: unknown): boolean {
  return rawSnapshot !== UNSNAPSHOTABLE && deepEqualData(raw, rawSnapshot);
}

function deepEqualData(a: unknown, b: unknown, depth = 0): boolean {
  if (Object.is(a, b)) return true;
  if (depth > 8 || a === null || b === null || typeof a !== 'object' || typeof b !== 'object') {
    return false;
  }
  if (Array.isArray(a)) {
    if (!Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i += 1) {
      if (!deepEqualData(a[i], b[i], depth + 1)) return false;
    }
    return true;
  }
  if (Array.isArray(b)) return false;
  const recA = a as Record<string, unknown>;
  const recB = b as Record<string, unknown>;
  const keysA = Object.keys(recA);
  const keysB = Object.keys(recB);
  if (keysA.length !== keysB.length) return false;
  for (let i = 0; i < keysA.length; i += 1) {
    const key = keysA[i];
    if (!Object.prototype.hasOwnProperty.call(recB, key)) return false;
    if (!deepEqualData(recA[key], recB[key], depth + 1)) return false;
  }
  return true;
}

function reconcileValue<T>(prev: T, next: T): T {
  return deepEqualData(prev, next) ? prev : next;
}

function areMessageListsEqual(a: readonly ChatMessage[], b: readonly ChatMessage[]): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (!Object.is(a[i], b[i])) return false;
  }
  return true;
}

function isCaptionEqual(a: ChatCaptionSlice | null, b: ChatCaptionSlice | null): boolean {
  if (Object.is(a, b)) return true;
  if (!a || !b) return false;
  return Object.is(a.turnId, b.turnId)
    && Object.is(a.segmentId, b.segmentId)
    && Object.is(a.text, b.text)
    && Object.is(a.isEnded, b.isEnded);
}

function reconcileFlatSlice<T extends object>(
  prev: T,
  nextRaw: Record<string, unknown>,
  keys: readonly (keyof T)[],
  deepKeys?: ReadonlySet<keyof T>,
): T {
  let changed = false;
  const candidate: Record<string, unknown> = {};
  const prevRec = prev as Record<string, unknown>;

  for (const key of keys) {
    const keyStr = key as string;
    const prevVal = prevRec[keyStr];
    const incomingVal = nextRaw[keyStr];
    const resolvedVal = deepKeys?.has(key)
      ? reconcileValue(prevVal, incomingVal)
      : incomingVal;
    if (resolvedVal !== undefined) {
      candidate[keyStr] = resolvedVal;
    }
    if (!Object.is(prevVal, resolvedVal)) {
      changed = true;
    }
  }

  return changed ? (candidate as T) : prev;
}

function mergePatchKeys<T extends object>(
  prev: T,
  validatedPatch: Record<string, unknown>,
  rawPatch: Record<string, unknown>,
  keys: readonly (keyof T)[],
  deepKeys?: ReadonlySet<keyof T>,
): T {
  const merged: Record<string, unknown> = { ...(prev as Record<string, unknown>) };
  for (const key of keys) {
    const keyStr = key as string;
    if (Object.prototype.hasOwnProperty.call(rawPatch, keyStr)) {
      merged[keyStr] = validatedPatch[keyStr];
    }
  }
  return reconcileFlatSlice(prev, merged, keys, deepKeys);
}

const SURFACE_DEEP_KEYS: ReadonlySet<keyof ChatSurfaceSlice> = new Set(['compactUnfoldFrom']);
const COMPOSER_DEEP_KEYS: ReadonlySet<keyof ChatComposerSlice> = new Set(['composerAttachments']);
const AVATAR_REQUEST_DEEP_KEYS: ReadonlySet<keyof AvatarToolRequestSlice> = new Set(AVATAR_TOOL_REQUEST_KEYS);
const EXTENSION_TOP_DEEP_KEYS: ReadonlySet<keyof Omit<ChatExtensionsSlice, 'avatarToolRequests'>> = new Set([
  'galgameOptions',
  'choicePrompt',
  'theaterPresentation',
  'visitBar',
]);

type AnySliceSubscriber = {
  selector: (slices: ChatStoreSlices) => unknown;
  listener: () => void;
  isEqual: (a: unknown, b: unknown) => boolean;
  lastValue: unknown;
};

function reportSubscriberError(stage: 'selector' | 'listener' | 'errorReset', error: unknown): void {
  // Error name only: error messages can include private chat content.
  const name = error instanceof Error ? error.name : typeof error;
  console.warn('[neko-chat] chat store subscriber failed', { stage, error: name });
}

export function createChatStore(initialProps?: Record<string, unknown>): ChatStore {
  let snapshot: ChatStoreSlices = {
    messages: EMPTY_MESSAGES,
    caption: null,
    surface: EMPTY_SURFACE,
    composer: EMPTY_COMPOSER,
    extensions: EMPTY_EXTENSIONS,
    chrome: EMPTY_CHROME,
    handlers: EMPTY_HANDLERS,
  };
  let errorResetSeq = 0;
  let validatedMessageCache = new WeakMap<object, CachedValidatedMessage>();

  const sliceSubscribers = new Set<AnySliceSubscriber>();
  const errorResetListeners = new Set<() => void>();

  function resolveValidatedMessage(raw: unknown, index: number): ChatMessage | null {
    if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
      const record = raw as Record<string, unknown>;
      const cached = validatedMessageCache.get(record);
      if (cached && matchesMessageSnapshot(record, cached.rawSnapshot)) {
        return cached.validated;
      }
      const rawSnapshot = captureMessageSnapshot(record);
      const validated = validateAndRepairMessage(raw, index);
      if (rawSnapshot !== UNSNAPSHOTABLE) {
        validatedMessageCache.set(record, { rawSnapshot, validated });
      }
      if (validated && validated !== record) {
        const validatedSnapshot = captureMessageSnapshot(validated as unknown as Record<string, unknown>);
        if (validatedSnapshot !== UNSNAPSHOTABLE) {
          validatedMessageCache.set(validated, {
            rawSnapshot: validatedSnapshot,
            validated,
          });
        }
      }
      return validated;
    }
    return validateAndRepairMessage(raw, index);
  }

  function validateMessageList(rawList: readonly unknown[]): readonly ChatMessage[] {
    if (rawList.length === 0) return EMPTY_MESSAGES;
    const next: ChatMessage[] = [];
    for (let i = 0; i < rawList.length; i += 1) {
      const validated = resolveValidatedMessage(rawList[i], i);
      if (validated) next.push(validated);
    }
    return next.length === 0 ? EMPTY_MESSAGES : next;
  }

  function commit(
    nextSlices: Partial<ChatStoreSlices>,
    options: { forceErrorReset?: boolean } = {},
  ): void {
    const nextMessages = nextSlices.messages ?? snapshot.messages;
    const nextCaption = nextSlices.caption !== undefined ? nextSlices.caption : snapshot.caption;
    const nextSurface = nextSlices.surface ?? snapshot.surface;
    const nextComposer = nextSlices.composer ?? snapshot.composer;
    const nextExtensions = nextSlices.extensions ?? snapshot.extensions;
    const nextChrome = nextSlices.chrome ?? snapshot.chrome;
    const nextHandlers = nextSlices.handlers ?? snapshot.handlers;

    const slicesChanged = !Object.is(nextMessages, snapshot.messages)
      || !Object.is(nextCaption, snapshot.caption)
      || !Object.is(nextSurface, snapshot.surface)
      || !Object.is(nextComposer, snapshot.composer)
      || !Object.is(nextExtensions, snapshot.extensions)
      || !Object.is(nextChrome, snapshot.chrome)
      || !Object.is(nextHandlers, snapshot.handlers);

    if (slicesChanged) {
      snapshot = {
        messages: nextMessages,
        caption: nextCaption,
        surface: nextSurface,
        composer: nextComposer,
        extensions: nextExtensions,
        chrome: nextChrome,
        handlers: nextHandlers,
      };
    }

    const shouldBumpErrorReset = Boolean(options.forceErrorReset || slicesChanged);
    if (shouldBumpErrorReset) {
      errorResetSeq += 1;
    }

    if (slicesChanged && sliceSubscribers.size > 0) {
      const toNotify: Array<() => void> = [];
      for (const subscriber of Array.from(sliceSubscribers)) {
        if (!sliceSubscribers.has(subscriber)) continue;
        try {
          const nextValue = subscriber.selector(snapshot);
          if (!subscriber.isEqual(subscriber.lastValue, nextValue)) {
            subscriber.lastValue = nextValue;
            toNotify.push(subscriber.listener);
          }
        } catch (error) {
          reportSubscriberError('selector', error);
        }
      }
      for (const notify of toNotify) {
        try {
          notify();
        } catch (error) {
          reportSubscriberError('listener', error);
        }
      }
    }

    if (shouldBumpErrorReset && errorResetListeners.size > 0) {
      for (const listener of Array.from(errorResetListeners)) {
        if (!errorResetListeners.has(listener)) continue;
        try {
          listener();
        } catch (error) {
          reportSubscriberError('errorReset', error);
        }
      }
    }
  }

  function reconcileExtensionsFromRecord(
    prev: ChatExtensionsSlice,
    source: Record<string, unknown>,
  ): ChatExtensionsSlice {
    const nextRequests = reconcileFlatSlice(
      prev.avatarToolRequests,
      source,
      AVATAR_TOOL_REQUEST_KEYS,
      AVATAR_REQUEST_DEEP_KEYS,
    );
    let changed = !Object.is(nextRequests, prev.avatarToolRequests);
    const candidate: Record<string, unknown> = {
      avatarToolRequests: nextRequests,
    };
    const prevRec = prev as unknown as Record<string, unknown>;
    for (const key of EXTENSION_TOP_KEYS) {
      const prevVal = prevRec[key];
      const incomingVal = source[key];
      const resolvedVal = EXTENSION_TOP_DEEP_KEYS.has(key)
        ? reconcileValue(prevVal, incomingVal)
        : incomingVal;
      if (resolvedVal !== undefined) {
        candidate[key] = resolvedVal;
      }
      if (!Object.is(prevVal, resolvedVal)) {
        changed = true;
      }
    }
    return changed ? (candidate as unknown as ChatExtensionsSlice) : prev;
  }

  const store: ChatStore = {
    getSnapshot() {
      return snapshot;
    },

    subscribeSlice<T>(
      selector: (slices: ChatStoreSlices) => T,
      listener: () => void,
      isEqual: (a: T, b: T) => boolean = Object.is,
    ) {
      const entry: AnySliceSubscriber = {
        selector: selector as (slices: ChatStoreSlices) => unknown,
        listener,
        isEqual: isEqual as (a: unknown, b: unknown) => boolean,
        lastValue: selector(snapshot),
      };
      sliceSubscribers.add(entry);
      return () => {
        sliceSubscribers.delete(entry);
      };
    },

    getErrorResetSeq() {
      return errorResetSeq;
    },

    subscribeErrorReset(listener: () => void) {
      errorResetListeners.add(listener);
      return () => {
        errorResetListeners.delete(listener);
      };
    },

    appendMessage(raw: unknown): ChatMessage | null {
      // Do not fabricate or inject turnId for direct callers such as yui-guide-* messages.
      const validated = resolveValidatedMessage(raw, snapshot.messages.length);
      if (!validated) {
        return null;
      }
      const nextMessages = [...snapshot.messages, validated];
      commit({ messages: nextMessages });
      return validated;
    },

    patchMessage(id: string, patch: Record<string, unknown>): ChatMessage | null {
      const messages = snapshot.messages;
      let targetIndex = -1;
      for (let i = messages.length - 1; i >= 0; i -= 1) {
        if (messages[i].id === id) {
          targetIndex = i;
          break;
        }
      }
      if (targetIndex < 0) {
        return null;
      }
      const existing = messages[targetIndex];
      const candidate: Record<string, unknown> = {
        ...existing,
        ...patch,
        id: existing.id,
      };
      const validated = validateAndRepairMessage(candidate, targetIndex);
      if (!validated) {
        return null;
      }
      if (deepEqualData(existing, validated)) {
        return existing;
      }
      const validatedSnapshot = captureMessageSnapshot(validated as unknown as Record<string, unknown>);
      if (validatedSnapshot !== UNSNAPSHOTABLE) {
        validatedMessageCache.set(validated, {
          rawSnapshot: validatedSnapshot,
          validated,
        });
      }
      const nextMessages = messages.slice();
      nextMessages[targetIndex] = validated;
      commit({ messages: nextMessages });
      return validated;
    },

    removeMessages(ids: readonly string[]): void {
      if (ids.length === 0) return;
      const idSet = new Set(ids);
      const nextMessages = snapshot.messages.filter(message => !idSet.has(message.id));
      if (nextMessages.length === snapshot.messages.length) {
        return;
      }
      commit({ messages: nextMessages.length === 0 ? EMPTY_MESSAGES : nextMessages });
    },

    replaceMessages(rawList: readonly unknown[]): void {
      if (!Array.isArray(rawList)) {
        chatWindowPropsSchema.parse({ messages: rawList });
        return;
      }
      const validated = validateMessageList(rawList);
      const nextMessages = areMessageListsEqual(snapshot.messages, validated)
        ? snapshot.messages
        : validated;
      commit({ messages: nextMessages });
    },

    setCaption(caption: ChatCaptionSlice | null): void {
      const nextCaption = isCaptionEqual(snapshot.caption, caption)
        ? snapshot.caption
        : (caption ? { ...caption } : null);
      commit({ caption: nextCaption });
    },

    patchSurface(patch: Partial<ChatSurfaceSlice>): void {
      const rawPatch = patch as Record<string, unknown>;
      const parsed = surfaceSliceSchema.parse(rawPatch) as Record<string, unknown>;
      const nextSurface = mergePatchKeys(
        snapshot.surface,
        parsed,
        rawPatch,
        SURFACE_KEYS,
        SURFACE_DEEP_KEYS,
      );
      commit({ surface: nextSurface });
    },

    patchComposer(patch: Partial<ChatComposerSlice>): void {
      const rawPatch = patch as Record<string, unknown>;
      const parsed = composerSliceSchema.parse(rawPatch) as Record<string, unknown>;
      const nextComposer = mergePatchKeys(
        snapshot.composer,
        parsed,
        rawPatch,
        COMPOSER_KEYS,
        COMPOSER_DEEP_KEYS,
      );
      commit({ composer: nextComposer });
    },

    patchExtensions(patch: ChatExtensionsPatch): void {
      const rawPatch = patch as Record<string, unknown>;
      const topRaw: Record<string, unknown> = {};
      for (const key of EXTENSION_TOP_KEYS) {
        if (Object.prototype.hasOwnProperty.call(rawPatch, key)) {
          topRaw[key] = rawPatch[key];
        }
      }
      const parsedTop = extensionTopSliceSchema.parse(topRaw) as Record<string, unknown>;

      let nextRequests = snapshot.extensions.avatarToolRequests;
      if (Object.prototype.hasOwnProperty.call(rawPatch, 'avatarToolRequests')) {
        const incomingRequests = rawPatch.avatarToolRequests;
        if (incomingRequests !== undefined) {
          if (typeof incomingRequests !== 'object' || incomingRequests === null || Array.isArray(incomingRequests)) {
            avatarToolRequestsSchema.parse(incomingRequests);
            return;
          }
          const rawReqPatch = incomingRequests as Record<string, unknown>;
          const parsedReq = avatarToolRequestsSchema.parse(rawReqPatch) as Record<string, unknown>;
          nextRequests = mergePatchKeys(
            snapshot.extensions.avatarToolRequests,
            parsedReq,
            rawReqPatch,
            AVATAR_TOOL_REQUEST_KEYS,
            AVATAR_REQUEST_DEEP_KEYS,
          );
        }
      }

      const mergedTop: Record<string, unknown> = {
        ...(snapshot.extensions as unknown as Record<string, unknown>),
      };
      for (const key of EXTENSION_TOP_KEYS) {
        if (Object.prototype.hasOwnProperty.call(rawPatch, key)) {
          mergedTop[key] = parsedTop[key];
        }
      }
      for (const key of AVATAR_TOOL_REQUEST_KEYS) {
        mergedTop[key] = (nextRequests as Record<string, unknown>)[key];
      }
      const nextExtensions = reconcileExtensionsFromRecord(snapshot.extensions, mergedTop);
      commit({ extensions: nextExtensions });
    },

    patchChrome(patch: Partial<ChatChromeLabelsSlice>): void {
      const rawPatch = patch as Record<string, unknown>;
      const parsed = chromeSliceSchema.parse(rawPatch) as Record<string, unknown>;
      const nextChrome = mergePatchKeys(snapshot.chrome, parsed, rawPatch, CHROME_KEYS);
      commit({ chrome: nextChrome });
    },

    setHandlers(handlers: Partial<ChatWindowHandlers>): void {
      const rawPatch = handlers as Record<string, unknown>;
      const parsed = stabilizeParsedCallbackIdentities(
        rawPatch,
        handlersSliceSchema.parse(rawPatch) as Record<string, unknown>,
      );
      const nextHandlers = mergePatchKeys(snapshot.handlers, parsed, rawPatch, HANDLER_KEYS);
      commit({ handlers: nextHandlers });
    },

    ingestLegacyProps(rawProps: Record<string, unknown> | undefined): void {
      if (rawProps !== undefined && (typeof rawProps !== 'object' || rawProps === null || Array.isArray(rawProps))) {
        chatWindowNonMessagePropsSchema.parse(rawProps);
        return;
      }
      const source: Record<string, unknown> = rawProps ?? {};
      if (Object.prototype.hasOwnProperty.call(source, 'messages')
        && source.messages !== undefined
        && !Array.isArray(source.messages)) {
        chatWindowPropsSchema.parse({ messages: source.messages });
        return;
      }

      // Validate all non-message props strictly (invalid props such as
      // `{ composerHidden: 'yes' }` throw before mutating any slice) while
      // leaving `messages` to the per-message WeakMap ingress cache.
      const parsedNonMessage = parseChatWindowNonMessageProps(source) as Record<string, unknown>;

      const validatedMessages = Array.isArray(source.messages)
        ? validateMessageList(source.messages)
        : EMPTY_MESSAGES;
      const nextMessages = areMessageListsEqual(snapshot.messages, validatedMessages)
        ? snapshot.messages
        : validatedMessages;

      const nextSurface = reconcileFlatSlice(
        snapshot.surface,
        parsedNonMessage,
        SURFACE_KEYS,
        SURFACE_DEEP_KEYS,
      );
      const nextComposer = reconcileFlatSlice(
        snapshot.composer,
        parsedNonMessage,
        COMPOSER_KEYS,
        COMPOSER_DEEP_KEYS,
      );
      const nextExtensions = reconcileExtensionsFromRecord(snapshot.extensions, parsedNonMessage);
      const nextChrome = reconcileFlatSlice(snapshot.chrome, parsedNonMessage, CHROME_KEYS);
      const nextHandlers = reconcileFlatSlice(snapshot.handlers, parsedNonMessage, HANDLER_KEYS);

      // Always bump errorResetSeq on every ingestLegacyProps() call, even when
      // every slice is shallow-equal, so ChatErrorBoundary recovers from
      // transient non-data render errors on the next host render.
      commit(
        {
          messages: nextMessages,
          surface: nextSurface,
          composer: nextComposer,
          extensions: nextExtensions,
          chrome: nextChrome,
          handlers: nextHandlers,
        },
        { forceErrorReset: true },
      );
    },

    dispose(): void {
      sliceSubscribers.clear();
      errorResetListeners.clear();
      validatedMessageCache = new WeakMap<object, CachedValidatedMessage>();
    },

    getSubscriberCount(): number {
      return sliceSubscribers.size + errorResetListeners.size;
    },
  };

  if (initialProps !== undefined) {
    store.ingestLegacyProps(initialProps);
  }

  return store;
}
