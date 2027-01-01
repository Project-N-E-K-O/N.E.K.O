import { useCallback } from 'react';
import type { Practice } from '../../practice';
import type { AvatarToolManagerAnchorRect } from '../../avatar-tools/manager/AvatarToolItemManager';
import type { useAvatarToolRuntime } from '../../avatar-tools/runtime';
import CompactToolHangers, { type CompactToolbarEntry } from './CompactToolHangers';
import {
  PlayTogetherPopoverContent,
  WatchTogetherPopoverContent,
  type CompactToolPopoverSpec,
} from './CompactToolPopover';
import { CompactStickerPopoverContent } from './CompactStickerPopover';
import { CompactPluginMotif } from './CompactPluginMotif';
import { CompactPluginPopoverContent, type CompactPluginPopoverView } from './CompactPluginPopover';
import {
  isCompactPluginItemId,
  makeCompactPluginItemId,
  parseCompactPluginId,
  type CompactToolbarItemId,
} from './compactToolbarItems';
import {
  isPluginAttentionStatus,
  isPluginRunningStatus,
  resolveToolbarPluginAction,
} from './compactToolbarPlugins';
import { NekoIcon, type NekoIconName } from '../../ui/NekoIcon';
import { i18n } from '../../i18n';
import type { MiniGameLaunchType, WatchTogetherLaunchRequest } from '../../message-schema';
import {
  getAvatarToolItemLabel,
  type AvatarToolItem,
  withAvatarToolAssetVersion,
} from '../../avatar-tools/selection';
import type { ChatWindowProps } from '../../App';
import type { CompactHistory } from '../history/useCompactHistory';
import type { CompactSpeechPresentation } from '../useCompactSpeechPresentation';
import type { CompactToolDrawerState } from './useCompactToolDrawer';
import type { CompactToolPlacement } from './useCompactToolPlacement';

// 一次性的工具：点完那一串收回。开关型（翻译、灵感）和道具点了不收
const COMPACT_ONE_SHOT_TOOLS = new Set<string>(['screenshot', 'import', 'export', 'jukebox']);
// 内置的四个道具是线描图标，和工具一个画法；用户自己做的用它自己的图
const COMPACT_PROP_ICONS: Partial<Record<string, NekoIconName>> = {
  lollipop: 'lollipop',
  fist: 'paw',
  hammer: 'hammer',
  rps: 'rps',
};

type CompactToolDrawerProps = {
  practice?: Practice | null;
  host: Pick<ChatWindowProps,
    | 'importImageButtonLabel' | 'screenshotButtonLabel'
    | 'importImageButtonAriaLabel' | 'screenshotButtonAriaLabel' | 'jukeboxButtonAriaLabel'
    | 'translateButtonLabel' | 'translateButtonAriaLabel' | 'galgameToggleButtonAriaLabel'
    | 'onComposerImportImage' | 'onComposerScreenshot' | 'onJukeboxClick'
    | 'onMiniGameLaunch' | 'onWatchTogetherLaunch' | 'onOpenPowerDetail'
    | 'onTranslateToggle' | 'onGalgameModeToggle'>;
  composerDisabled: boolean;
  translateEnabled: boolean;
  galgameModeEnabled: boolean;
  galgameToggleButtonLabel: string;
  toolIconItems: readonly AvatarToolItem[];
  avatarToolRuntime: ReturnType<typeof useAvatarToolRuntime>;
  drawer: CompactToolDrawerState;
  placement: CompactToolPlacement;
  history: CompactHistory;
  compactInputRef: React.RefObject<HTMLTextAreaElement>;
  guardCompactPointerHard: () => void;
  setCompactSpeechExpandedState: CompactSpeechPresentation['setCompactSpeechExpandedState'];
  setAvatarToolManagerAnchorRect: (anchor: AvatarToolManagerAnchorRect) => void;
  setAvatarToolManagerOpen: (open: boolean) => void;
};

export function CompactToolDrawer({
  practice,
  host,
  composerDisabled,
  translateEnabled,
  galgameModeEnabled,
  galgameToggleButtonLabel,
  toolIconItems,
  avatarToolRuntime,
  drawer,
  placement,
  history,
  compactInputRef,
  guardCompactPointerHard,
  setCompactSpeechExpandedState,
  setAvatarToolManagerAnchorRect,
  setAvatarToolManagerOpen,
}: CompactToolDrawerProps) {
  const {
    importImageButtonLabel = i18n('chat.importImage', 'Import Image'),
    screenshotButtonLabel = i18n('chat.screenshot', 'Screenshot'),
    importImageButtonAriaLabel,
    screenshotButtonAriaLabel,
    jukeboxButtonAriaLabel = i18n('chat.jukebox', 'Jukebox'),
    translateButtonLabel = i18n('subtitle.enable', 'Subtitle Translation'),
    translateButtonAriaLabel,
    galgameToggleButtonAriaLabel,
    onComposerImportImage,
    onComposerScreenshot,
    onJukeboxClick,
    onMiniGameLaunch,
    onWatchTogetherLaunch,
    onOpenPowerDetail,
    onTranslateToggle,
    onGalgameModeToggle,
  } = host;
  const {
    compactExportControlsVisible,
    compactExportControlsButtonLabel,
    handleCompactExportControlsToggle,
    restoreCompactExportHistoryToBottomForOutgoingMessage,
  } = history;
  const { compactGlassTop, compactToolbarLayout, compactToolPopoverVisible } = placement;
  const {
    activeToolId: activeAvatarToolId,
    clearTool: clearActiveAvatarToolSelection,
    selectTool: selectAvatarTool,
  } = avatarToolRuntime;
  const {
    setCompactToolbarEditing,
    compactToolPopoverId,
    setCompactToolPopoverId,
    compactPluginPopoverView,
    setCompactPluginPopoverView,
    compactStickerPopoverView,
    setCompactStickerPopoverView,
    compactStickerEditId,
    setCompactStickerEditId,
    setCompactPopoverReserve,
    compactToolPopoverFromKeyboard,
    setCompactToolPopoverFromKeyboard,
    compactPluginIntentSeqRef,
    compactExternalHint,
    pushCompactExternalHint,
    compactToolbarPlugins,
    stickerFilePickerActiveRef,
    hostStickerTurnFlags,
    visitActiveForSticker,
    compactToolbarStickers,
    compactToolbarIds,
    compactToolbarCandidateIds,
    compactToolbarGuideActive,
    changeCompactToolbar,
    closeCompactToolDrawer,
    compactDrawerShown,
    compactToolbarEditable,
    compactToolbarEditingShown,
    focusFirstCompactToolOnOpen,
  } = drawer;

  const resolvedImportImageAriaLabel = importImageButtonAriaLabel || importImageButtonLabel;
  const resolvedScreenshotAriaLabel = screenshotButtonAriaLabel || screenshotButtonLabel;
  const resolvedTranslateAriaLabel = translateButtonAriaLabel || translateButtonLabel;
  const resolvedGalgameAriaLabel = galgameToggleButtonAriaLabel || galgameToggleButtonLabel;

  const runCompactTool = (toolId: string, action: (() => void) | undefined) => () => {
    const inputWasFocused = document.activeElement === compactInputRef.current;
    action?.();
    if (!COMPACT_ONE_SHOT_TOOLS.has(toolId)) return;
    closeCompactToolDrawer();
    guardCompactPointerHard();
    if (inputWasFocused || toolId === 'import' || toolId === 'screenshot') {
      window.requestAnimationFrame(() => {
        const input = compactInputRef.current;
        if (input && !input.disabled) input.focus({ preventScroll: true });
      });
    }
  };
  const openCompactPluginPanel = useCallback((pluginId: string) => {
    compactPluginIntentSeqRef.current += 1;
    const ref = { page: 'plugin' as const, plugin: pluginId };
    if (onOpenPowerDetail) {
      onOpenPowerDetail(ref);
    } else {
      const hud = (window as unknown as {
        AgentHUD?: { openPowerWindow?: (detailRef: typeof ref) => void };
      }).AgentHUD;
      hud?.openPowerWindow?.(ref);
    }
    setCompactToolPopoverId(null);
  }, [onOpenPowerDetail]);

  const openCompactPluginPopover = useCallback((
    pluginId: string,
    view: CompactPluginPopoverView,
    fromKeyboard: boolean,
  ) => {
    compactPluginIntentSeqRef.current += 1;
    const itemId = makeCompactPluginItemId(pluginId);
    setCompactToolbarEditing(false);
    setCompactToolPopoverFromKeyboard(fromKeyboard);
    setCompactPluginPopoverView(view);
    setCompactToolPopoverId(itemId);
  }, []);

  const handleCompactPluginRunAction = useCallback(async (
    pluginId: string,
    entryId: string,
    options?: { openPopoverOnActionableError?: boolean },
  ) => {
    const intentSeq = options?.openPopoverOnActionableError
      ? ++compactPluginIntentSeqRef.current
      : compactPluginIntentSeqRef.current;
    const { result, feedback } = await compactToolbarPlugins.runQuickAction(pluginId, entryId);
    if (compactPluginIntentSeqRef.current !== intentSeq) return;
    if (!result.ok && options?.openPopoverOnActionableError) {
      if (
        result.errorCode === 'nekopower_disabled'
        || result.errorCode === 'plugin_not_running'
        || result.errorCode === 'plugin_needs_attention'
      ) {
        if (compactPluginIntentSeqRef.current === intentSeq) {
          openCompactPluginPopover(pluginId, 'quick', false);
          return;
        }
      }
    }
    if (options?.openPopoverOnActionableError) {
      pushCompactExternalHint(feedback.message, !result.ok);
    }
  }, [compactToolbarPlugins, openCompactPluginPopover, pushCompactExternalHint]);

  const handleCompactPluginToggle = useCallback(async (
    pluginId: string,
    nextEnabled: boolean,
    options?: { openPopoverOnActionableError?: boolean; pluginName?: string },
  ) => {
    const intentSeq = options?.openPopoverOnActionableError
      ? ++compactPluginIntentSeqRef.current
      : compactPluginIntentSeqRef.current;
    const { result, feedback } = await compactToolbarPlugins.togglePlugin(pluginId, nextEnabled);
    if (compactPluginIntentSeqRef.current !== intentSeq) return;
    if (!result.ok && options?.openPopoverOnActionableError) {
      if (
        result.errorCode === 'nekopower_disabled'
        || result.errorCode === 'plugin_needs_attention'
      ) {
        if (compactPluginIntentSeqRef.current === intentSeq) {
          openCompactPluginPopover(pluginId, 'quick', false);
          return;
        }
      }
    }
    if (options?.openPopoverOnActionableError) {
      const name = options.pluginName || pluginId;
      const text = result.ok
        ? (result.enabled
          ? i18n('chat.toolbarPluginStartedNamed', '{{name}} started', { name })
          : i18n('chat.toolbarPluginStoppedNamed', '{{name}} stopped', { name }))
        : feedback.message;
      pushCompactExternalHint(text, !result.ok);
    }
  }, [compactToolbarPlugins, openCompactPluginPopover, pushCompactExternalHint]);

  const compactToolbarEntryList: CompactToolbarEntry[] = [
    {
      id: 'screenshot',
      icon: 'screenshot',
      label: i18n('chat.toolDrawerScreenshot', 'Screenshot'),
      ariaLabel: resolvedScreenshotAriaLabel,
      isProp: false,
      disabled: composerDisabled,
      onActivate: runCompactTool('screenshot', onComposerScreenshot),
    },
    {
      id: 'import',
      icon: 'image-add',
      label: i18n('chat.toolDrawerImport', 'Image'),
      ariaLabel: resolvedImportImageAriaLabel,
      isProp: false,
      disabled: composerDisabled,
      onActivate: runCompactTool('import', onComposerImportImage),
    },
    {
      id: 'jukebox',
      icon: 'music',
      label: i18n('chat.toolDrawerJukebox', 'Music'),
      ariaLabel: jukeboxButtonAriaLabel,
      isProp: false,
      disabled: composerDisabled,
      onActivate: runCompactTool('jukebox', onJukeboxClick),
    },
    {
      id: 'galgame',
      icon: 'choices',
      label: i18n('chat.toolDrawerChoices', 'Ideas'),
      ariaLabel: resolvedGalgameAriaLabel,
      isProp: false,
      pressed: galgameModeEnabled,
      disabled: composerDisabled,
      extraClassName: 'composer-galgame-btn',
      onActivate: runCompactTool('galgame', onGalgameModeToggle),
    },
    {
      id: 'translate',
      icon: 'translate',
      label: i18n('chat.toolDrawerTranslate', 'Translate'),
      ariaLabel: resolvedTranslateAriaLabel,
      isProp: false,
      pressed: translateEnabled,
      disabled: composerDisabled,
      extraClassName: 'composer-translate-btn',
      onActivate: runCompactTool('translate', onTranslateToggle),
    },
    {
      id: 'export',
      icon: 'export',
      label: i18n('chat.toolDrawerExport', 'Export'),
      ariaLabel: compactExportControlsButtonLabel,
      isProp: false,
      pressed: compactExportControlsVisible,
      disabled: composerDisabled,
      onActivate: runCompactTool('export', handleCompactExportControlsToggle),
    },
    {
      id: 'play',
      icon: 'play',
      label: i18n('chat.toolDrawerPlay', 'Play together'),
      ariaLabel: i18n('chat.toolDrawerPlay', 'Play together'),
      isProp: false,
      hasPopup: true,
      disabled: composerDisabled || compactToolbarGuideActive,
      onActivate: (event) => {
        if (composerDisabled || compactToolbarGuideActive) return;
        compactPluginIntentSeqRef.current += 1;
        setCompactToolbarEditing(false);
        setCompactToolPopoverFromKeyboard(event.detail === 0);
        setCompactToolPopoverId(current => (current === 'play' ? null : 'play'));
      },
    },
    {
      id: 'watch',
      icon: 'watch',
      label: i18n('chat.toolDrawerWatch', 'Watch together'),
      ariaLabel: i18n('chat.toolDrawerWatch', 'Watch together'),
      isProp: false,
      hasPopup: true,
      disabled: composerDisabled || compactToolbarGuideActive,
      onActivate: (event) => {
        if (composerDisabled || compactToolbarGuideActive) return;
        compactPluginIntentSeqRef.current += 1;
        setCompactToolbarEditing(false);
        setCompactToolPopoverFromKeyboard(event.detail === 0);
        setCompactToolPopoverId(current => (current === 'watch' ? null : 'watch'));
      },
    },
    {
      id: 'sticker',
      icon: 'sticker',
      label: i18n('chat.toolDrawerSticker', 'Stickers'),
      ariaLabel: i18n('chat.toolDrawerSticker', 'Stickers'),
      isProp: false,
      hasPopup: true,
      disabled: composerDisabled || compactToolbarGuideActive,
      onActivate: (event) => {
        if (composerDisabled || compactToolbarGuideActive) return;
        compactPluginIntentSeqRef.current += 1;
        setCompactToolbarEditing(false);
        setCompactToolPopoverFromKeyboard(event.detail === 0);
        setCompactStickerEditId(null);
        setCompactStickerPopoverView('grid');
        setCompactToolPopoverId(current => (current === 'sticker' ? null : 'sticker'));
      },
    },
    ...toolIconItems.map((item): CompactToolbarEntry => {
      const label = getAvatarToolItemLabel(item);
      const icon = COMPACT_PROP_ICONS[item.id];
      return {
        id: item.id,
        ...(icon ? { icon } : { imageUrl: withAvatarToolAssetVersion(item.iconImagePath) }),
        label,
        ariaLabel: label,
        isProp: true,
        pressed: activeAvatarToolId === item.id,
        disabled: composerDisabled,
        // 点一下拿起、再点放下；拿着一样时点另一样就是换
        onActivate: event => selectAvatarTool(item, event),
      };
    }),
    ...compactToolbarPlugins.plugins.map((plugin): CompactToolbarEntry => {
      const itemId = makeCompactPluginItemId(plugin.id);
      const override = compactToolbarPlugins.overrides[plugin.id];
      const resolved = resolveToolbarPluginAction(plugin, override);
      const running = isPluginRunningStatus(plugin.status);
      const attention = isPluginAttentionStatus(plugin.status);
      const busy = compactToolbarPlugins.busyPlugins.has(plugin.id)
        || plugin.quick_actions.some(qa => compactToolbarPlugins.busyEntries.has(`${plugin.id}:${qa.id}`));
      return {
        id: itemId,
        customArt: <CompactPluginMotif pluginId={plugin.id} motifId={plugin.toolbar?.motif} />,
        label: plugin.name,
        ariaLabel: plugin.name,
        isProp: false,
        isPlugin: true,
        pressed: resolved.kind === 'toggle' ? running : undefined,
        hasPopup: resolved.kind === 'quick_actions',
        busy,
        attention,
        searchText: `${plugin.id} ${plugin.short_description} ${plugin.description}`,
        disabled: composerDisabled || compactToolbarGuideActive,
        onActivate: (event) => {
          if (composerDisabled || compactToolbarGuideActive) return;
          if (resolved.kind === 'quick_actions') {
            compactPluginIntentSeqRef.current += 1;
            setCompactToolbarEditing(false);
            setCompactToolPopoverFromKeyboard(event.detail === 0);
            if (compactToolPopoverId === itemId && compactPluginPopoverView === 'quick') {
              setCompactToolPopoverId(null);
            } else {
              setCompactPluginPopoverView('quick');
              setCompactToolPopoverId(itemId);
            }
            return;
          }
          if (resolved.kind === 'panel') {
            openCompactPluginPanel(plugin.id);
            return;
          }
          if (resolved.kind === 'entry') {
            setCompactToolPopoverId(null);
            void handleCompactPluginRunAction(plugin.id, resolved.entry.id, {
              openPopoverOnActionableError: true,
            });
            return;
          }
          // toggle
          setCompactToolPopoverId(null);
          void handleCompactPluginToggle(plugin.id, !running, {
            openPopoverOnActionableError: true,
            pluginName: plugin.name,
          });
        },
        onContextMenu: (event) => {
          if (composerDisabled || compactToolbarGuideActive) return;
          event.preventDefault();
          openCompactPluginPopover(plugin.id, 'mode', false);
        },
        onConfigureMode: (fromKeyboard) => {
          if (composerDisabled || compactToolbarGuideActive) return;
          openCompactPluginPopover(plugin.id, 'mode', fromKeyboard);
        },
      };
    }),
  ];
  const compactToolbarEntries = new Map(compactToolbarEntryList.map(entry => [entry.id, entry]));
  if (practice) {
    for (const entry of compactToolbarEntries.values()) {
      entry.disabled = !practice.handles.includes(entry.id);
      entry.pressed = practice.tool === entry.id;
      entry.onActivate = () => practice.activate(entry.id);
      entry.onContextMenu = undefined;
    }
  }
  const handleCompactToolbarChange = (nextIds: CompactToolbarItemId[]) => {
    // 拿掉的是开着的开关：顺手关上，不然没有地方能关它
    compactToolbarIds.forEach((id) => {
      if (nextIds.includes(id)) return;
      if (id === 'translate' && translateEnabled) onTranslateToggle?.();
      if (id === 'galgame' && galgameModeEnabled) onGalgameModeToggle?.();
      if (id === compactToolPopoverId) setCompactToolPopoverId(null);
    });
    changeCompactToolbar(nextIds);
  };
  const handleCompactToolbarEditingChange = (nextEditing: boolean) => {
    if (nextEditing) {
      compactPluginIntentSeqRef.current += 1;
      setCompactToolPopoverId(null);
    }
    setCompactToolbarEditing(nextEditing);
    if (!nextEditing) return;
    // 整理时文字那一行换成提示：手上的道具放下，光标离开打字框，展开着的她的全文收回
    clearActiveAvatarToolSelection({ insideHostWindow: true });
    setCompactSpeechExpandedState(false, { quiet: true });
    if (document.activeElement === compactInputRef.current) compactInputRef.current?.blur();
  };

  const handleCompactMiniGameSelect = (game: MiniGameLaunchType) => {
    onMiniGameLaunch?.(game);
    setCompactToolPopoverId(null);
    closeCompactToolDrawer();
    guardCompactPointerHard();
  };
  const handleCompactWatchTogetherLaunch = (request: WatchTogetherLaunchRequest) => {
    onWatchTogetherLaunch?.(request);
    setCompactToolPopoverId(null);
    closeCompactToolDrawer();
    guardCompactPointerHard();
  };

  let compactToolPopoverSpec: CompactToolPopoverSpec | null = null;
  if (compactToolPopoverVisible && compactToolPopoverId === 'play') {
    const playTitle = i18n('chat.toolDrawerPlay', 'Play together');
    compactToolPopoverSpec = {
      id: 'play',
      title: playTitle,
      ariaLabel: playTitle,
      className: 'compact-tool-pop--play',
      autoFocus: compactToolPopoverFromKeyboard ? 'first' : 'none',
      content: <PlayTogetherPopoverContent onSelect={handleCompactMiniGameSelect} />,
    };
  } else if (compactToolPopoverVisible && compactToolPopoverId === 'watch') {
    const watchTitle = i18n('chat.toolDrawerWatch', 'Watch together');
    compactToolPopoverSpec = {
      id: 'watch',
      title: watchTitle,
      ariaLabel: watchTitle,
      className: 'compact-tool-pop--watch',
      autoFocus: 'input',
      titleAction: (
        <button
          className="nk-btn nk-btn--tonal nk-btn--sm compact-tool-pop-open-scene"
          type="button"
          data-watch-action="open"
          onClick={() => handleCompactWatchTogetherLaunch({ mode: 'open' })}
        >
          {i18n('chat.watchPopoverOpenScene', 'Open library')}
        </button>
      ),
      content: <WatchTogetherPopoverContent onLaunch={handleCompactWatchTogetherLaunch} />,
    };
  } else if (compactToolPopoverVisible && compactToolPopoverId === 'sticker') {
    const stickerTitle = compactStickerPopoverView === 'add'
      ? i18n('chat.stickerAddTitle', 'Add sticker')
      : compactStickerPopoverView === 'manage'
        ? i18n('chat.stickerManageTitle', 'Manage stickers')
        : i18n('chat.toolDrawerSticker', 'Stickers');
    compactToolPopoverSpec = {
      id: 'sticker',
      title: stickerTitle,
      ariaLabel: stickerTitle,
      className: 'compact-tool-pop--sticker',
      autoFocus: compactToolPopoverFromKeyboard ? 'first' : 'none',
      suppressBlurCloseRef: stickerFilePickerActiveRef,
      layoutVersion: [
        compactStickerPopoverView,
        compactToolbarStickers.items.length,
        compactToolbarStickers.pendingCount,
        compactToolbarStickers.notice?.key ?? 0,
        compactStickerEditId ?? '',
      ].join(':'),
      titleAction: compactStickerPopoverView === 'grid' ? (
        <button
          type="button"
          className="nk-btn nk-btn--ghost nk-btn--sm compact-sticker-head-btn"
          data-compact-hit-region="true"
          data-sticker-action="open-manage"
          onClick={() => {
            setCompactStickerEditId(null);
            setCompactStickerPopoverView('manage');
          }}
        >
          {i18n('chat.stickerManage', 'Manage')}
        </button>
      ) : compactStickerPopoverView === 'add' ? (
        <button
          type="button"
          className="nk-btn nk-btn--ghost nk-btn--sm compact-sticker-head-btn"
          data-compact-hit-region="true"
          onClick={() => setCompactStickerPopoverView('grid')}
        >
          {i18n('chat.stickerBack', 'Back')}
        </button>
      ) : (
        <button
          type="button"
          className="nk-btn nk-btn--tonal nk-btn--sm compact-sticker-head-btn"
          data-compact-hit-region="true"
          onClick={() => {
            setCompactStickerEditId(null);
            setCompactStickerPopoverView('grid');
          }}
        >
          {i18n('chat.stickerDone', 'Done')}
        </button>
      ),
      content: (
        <CompactStickerPopoverContent
          view={compactStickerPopoverView}
          items={compactToolbarStickers.items}
          visibleItems={compactToolbarStickers.visibleItems}
          customCount={compactToolbarStickers.customCount}
          limits={compactToolbarStickers.limits}
          visionAvailable={compactToolbarStickers.visionAvailable}
          loading={compactToolbarStickers.loading}
          mutating={compactToolbarStickers.mutating}
          loadError={compactToolbarStickers.loadError}
          voiceActive={hostStickerTurnFlags.voiceActive}
          visitActive={visitActiveForSticker}
          pendingCount={compactToolbarStickers.pendingCount}
          pendingWaitingSpeech={compactToolbarStickers.pendingWaitingSpeech}
          notice={compactToolbarStickers.notice}
          initialEditId={compactStickerEditId}
          onChangeView={(nextView, editId) => {
            setCompactStickerEditId(editId ?? null);
            setCompactStickerPopoverView(nextView);
          }}
          onClearNotice={compactToolbarStickers.clearNotice}
          onRetryLoad={() => void compactToolbarStickers.refresh()}
          onSelectSticker={(item) => {
            if (compactToolbarStickers.queueStickerSend(item)) {
              restoreCompactExportHistoryToBottomForOutgoingMessage();
            }
          }}
          onFlushPendingNow={() => {
            compactToolbarStickers.flushPending();
          }}
          onUploadSticker={compactToolbarStickers.uploadSticker}
          onEditSticker={compactToolbarStickers.editSticker}
          onDeleteSticker={compactToolbarStickers.removeSticker}
          onMoveSticker={compactToolbarStickers.moveSticker}
          onToggleBuiltinHidden={compactToolbarStickers.toggleBuiltinHidden}
          onShowNotice={compactToolbarStickers.showNotice}
          onFilePickerActiveChange={(active) => {
            stickerFilePickerActiveRef.current = active;
          }}
        />
      ),
    };
  } else if (compactToolPopoverVisible && compactToolPopoverId && isCompactPluginItemId(compactToolPopoverId)) {
    const pluginId = parseCompactPluginId(compactToolPopoverId);
    const plugin = pluginId ? compactToolbarPlugins.pluginsById.get(pluginId) : undefined;
    if (plugin) {
      const override = compactToolbarPlugins.overrides[plugin.id];
      const feedback = compactToolbarPlugins.feedbackByPlugin[plugin.id] ?? null;
      const hasCustomOverride = Boolean(override && override.mode !== 'auto');
      const toggling = compactToolbarPlugins.busyPlugins.has(plugin.id);
      compactToolPopoverSpec = {
        id: compactToolPopoverId,
        title: plugin.name,
        ariaLabel: plugin.name,
        className: 'compact-tool-pop--plugin',
        autoFocus: compactToolPopoverFromKeyboard ? 'first' : 'none',
        layoutVersion: [
          compactPluginPopoverView,
          feedback?.timestamp ?? 0,
          feedback?.code ?? '',
          override?.mode ?? 'auto',
          override?.entryId ?? '',
          plugin.status,
          compactToolbarPlugins.nekopowerEnabled ? '1' : '0',
        ].join(':'),
        titleAction: (
          <div className="compact-plugin-pop-head-actions">
            {hasCustomOverride ? (
              <span className="compact-plugin-mode-chip is-user">
                {i18n('chat.toolbarPluginModeCustomBadge', 'Custom')}
              </span>
            ) : null}
            {compactPluginPopoverView === 'mode' ? (
              <button
                type="button"
                className="compact-plugin-pop-icon-btn"
                data-plugin-popover-action="back-quick"
                aria-label={i18n('chat.toolbarPluginBackToQuick', 'Back to quick actions')}
                onClick={() => setCompactPluginPopoverView('quick')}
              >
                <NekoIcon name="chev-left" />
              </button>
            ) : (
              <button
                type="button"
                className="compact-plugin-pop-icon-btn"
                data-plugin-popover-action="open-mode"
                aria-label={i18n('chat.toolbarPluginConfigureMode', 'Configure {{name}} click action', { name: plugin.name })}
                onClick={() => setCompactPluginPopoverView('mode')}
              >
                <NekoIcon name="gear" />
              </button>
            )}
          </div>
        ),
        content: (
          <CompactPluginPopoverContent
            plugin={plugin}
            view={compactPluginPopoverView}
            nekopowerEnabled={compactToolbarPlugins.nekopowerEnabled}
            override={override}
            toggling={toggling}
            enablingNekoPower={compactToolbarPlugins.enablingNekoPower}
            busyEntries={compactToolbarPlugins.busyEntries}
            feedback={feedback}
            onRunQuickAction={(id, entryId) => {
              void handleCompactPluginRunAction(id, entryId);
            }}
            onTogglePlugin={(id, nextEnabled) => {
              void handleCompactPluginToggle(id, nextEnabled);
            }}
            onOpenPanel={openCompactPluginPanel}
            onEnableNekoPower={() => {
              void compactToolbarPlugins.enableNekoPower(plugin.id);
            }}
            onSelectOverride={compactToolbarPlugins.setOverride}
          />
        ),
      };
    }
  }

  return (
    <CompactToolHangers
      open={compactDrawerShown}
      layout={compactToolbarLayout}
      glassTop={compactGlassTop}
      entries={compactToolbarEntries}
      ids={compactToolbarIds}
      candidates={compactToolbarCandidateIds}
      heldId={practice ? practice.tool : activeAvatarToolId}
      editing={compactToolbarEditingShown}
      editable={compactToolbarEditable}
      focusFirstOnOpen={focusFirstCompactToolOnOpen}
      onIdsChange={handleCompactToolbarChange}
      onEditingChange={handleCompactToolbarEditingChange}
      popover={compactToolPopoverSpec}
      onPopoverClose={() => {
        compactPluginIntentSeqRef.current += 1;
        setCompactStickerEditId(null);
        setCompactStickerPopoverView('grid');
        setCompactToolPopoverId(null);
      }}
      onPopoverReserveChange={setCompactPopoverReserve}
      externalHint={compactExternalHint}
      onManageProps={(rect) => {
        setAvatarToolManagerAnchorRect({
          left: rect.left,
          top: rect.top,
          right: rect.right,
          bottom: rect.bottom,
          width: rect.width,
          height: rect.height,
        });
        setAvatarToolManagerOpen(true);
      }}
    />
  );
}
