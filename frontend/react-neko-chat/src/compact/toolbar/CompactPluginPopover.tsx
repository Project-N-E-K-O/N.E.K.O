// 紧凑聊天条插件浮层内容：共用 CompactToolPopover 外壳，在「快捷面板」与「点击方式设置」间原地切换，
// 不改动 popover spec.id，确保点击快捷动作、切换启停开关、切换视图时绝不重播入场动画或发生跳变。
import type { KeyboardEvent as ReactKeyboardEvent } from 'react';
import { useRef } from 'react';
import {
  isPluginAttentionStatus,
  isPluginRunningStatus,
  resolveEffectiveAutoAction,
  type ResolvedToolbarPluginAction,
  type ToolbarPluginActionMode,
  type ToolbarPluginOverride,
  type ToolbarPluginSummary,
} from './compactToolbarPlugins';
import { i18n } from '../../i18n';
import { NekoIcon, type NekoIconName } from '../../ui/NekoIcon';
import type { CompactPluginFeedback } from './useCompactToolbarPlugins';

export type CompactPluginPopoverView = 'quick' | 'mode';

const ALLOWED_ACTION_ICONS = new Set<NekoIconName>([
  'bolt',
  'star',
  'puzzle',
  'sliders',
  'gear',
  'search',
  'external',
  'link',
  'music',
  'palette',
  'play',
  'watch',
  'export',
  'translate',
  'choices',
  'screenshot',
  'image-add',
  'props',
]);

function resolveQuickActionIcon(rawIcon?: string): NekoIconName {
  if (rawIcon && ALLOWED_ACTION_ICONS.has(rawIcon as NekoIconName)) {
    return rawIcon as NekoIconName;
  }
  return 'bolt';
}

function formatActionKindLabel(action: ResolvedToolbarPluginAction): string {
  switch (action.kind) {
    case 'quick_actions':
      return i18n('chat.toolbarPluginModeQuick', 'Open quick panel');
    case 'entry':
      return i18n('chat.toolbarPluginModeEntryNamed', 'Run {{name}}', { name: action.entry.name });
    case 'panel':
      return i18n('chat.toolbarPluginModePanel', 'Open full panel');
    case 'toggle':
      return i18n('chat.toolbarPluginModeToggle', 'Toggle on/off');
  }
}

function formatPluginStatusText(status: string, toggling: boolean): string {
  if (toggling) return i18n('chat.toolbarPluginStatusSwitching', 'Switching…');
  if (status === 'running') return i18n('chat.toolbarPluginStatusRunning', 'Running');
  if (status === 'standby') return i18n('chat.toolbarPluginStatusStandby', 'Standby');
  if (isPluginAttentionStatus(status)) return i18n('chat.toolbarPluginStatusAttention', 'Needs attention');
  return i18n('chat.toolbarPluginStatusStopped', 'Stopped');
}

export type CompactPluginPopoverContentProps = {
  plugin: ToolbarPluginSummary;
  view: CompactPluginPopoverView;
  nekopowerEnabled: boolean;
  override?: ToolbarPluginOverride | null;
  toggling: boolean;
  enablingNekoPower: boolean;
  busyEntries: ReadonlySet<string>;
  feedback?: CompactPluginFeedback | null;
  onRunQuickAction: (pluginId: string, entryId: string) => void;
  onTogglePlugin: (pluginId: string, nextEnabled: boolean) => void;
  onOpenPanel: (pluginId: string) => void;
  onEnableNekoPower: () => void;
  onSelectOverride: (pluginId: string, override: ToolbarPluginOverride | null) => void;
};

export function CompactPluginPopoverContent({
  plugin,
  view,
  nekopowerEnabled,
  override,
  toggling,
  enablingNekoPower,
  busyEntries,
  feedback,
  onRunQuickAction,
  onTogglePlugin,
  onOpenPanel,
  onEnableNekoPower,
  onSelectOverride,
}: CompactPluginPopoverContentProps) {
  const qaButtonsRef = useRef<Array<HTMLButtonElement | null>>([]);
  const running = isPluginRunningStatus(plugin.status);
  const needsAttention = isPluginAttentionStatus(plugin.status);

  const handleQaKeyDown = (index: number, event: ReactKeyboardEvent<HTMLButtonElement>) => {
    const count = plugin.quick_actions.length;
    if (count <= 1) return;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      event.preventDefault();
      qaButtonsRef.current[(index + 1) % count]?.focus();
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      event.preventDefault();
      qaButtonsRef.current[(index - 1 + count) % count]?.focus();
    }
  };

  if (view === 'mode') {
    const selectedMode: ToolbarPluginActionMode = override?.mode ?? 'auto';
    const selectedEntryId = override?.mode === 'entry'
      ? (override.entryId ?? plugin.quick_actions[0]?.id)
      : undefined;
    const autoResolved = resolveEffectiveAutoAction(plugin);
    const autoKindLabel = formatActionKindLabel(autoResolved);
    const autoSub = autoResolved.source === 'developer'
      ? i18n('chat.toolbarPluginModeAutoDev', 'Developer pick: {{action}}', { action: autoKindLabel })
      : i18n('chat.toolbarPluginModeAutoCap', 'Auto: {{action}}', { action: autoKindLabel });

    const options: Array<{
      mode: ToolbarPluginActionMode;
      title: string;
      sub: string;
      disabled: boolean;
    }> = [
      {
        mode: 'auto',
        title: i18n('chat.toolbarPluginModeAuto', 'Automatic'),
        sub: autoSub,
        disabled: false,
      },
      {
        mode: 'quick_actions',
        title: i18n('chat.toolbarPluginModeQuick', 'Open quick panel'),
        sub: plugin.quick_actions.length > 0
          ? i18n('chat.toolbarPluginModeQuickCount', '{{count}} quick actions', {
            count: String(plugin.quick_actions.length),
          })
          : i18n('chat.toolbarPluginModeQuickNone', 'No quick actions provided'),
        disabled: plugin.quick_actions.length === 0,
      },
      {
        mode: 'entry',
        title: i18n('chat.toolbarPluginModeEntry', 'Run one action directly'),
        sub: plugin.quick_actions.length > 0
          ? i18n('chat.toolbarPluginModeEntrySub', 'One click runs the chosen action')
          : i18n('chat.toolbarPluginModeQuickNone', 'No quick actions provided'),
        disabled: plugin.quick_actions.length === 0,
      },
      {
        mode: 'panel',
        title: i18n('chat.toolbarPluginModePanel', 'Open full panel'),
        sub: plugin.has_panel
          ? i18n('chat.toolbarPluginModePanelSub', 'Jump straight to this plugin page')
          : i18n('chat.toolbarPluginModePanelNone', 'No standalone panel'),
        disabled: !plugin.has_panel,
      },
      {
        mode: 'toggle',
        title: i18n('chat.toolbarPluginModeToggle', 'Toggle on/off'),
        sub: i18n('chat.toolbarPluginModeToggleSub', 'Click orb to start or stop'),
        disabled: false,
      },
    ];

    const chooseMode = (mode: ToolbarPluginActionMode) => {
      if (mode === 'auto') {
        onSelectOverride(plugin.id, null);
        return;
      }
      if (mode === 'entry') {
        const entryId = selectedEntryId ?? plugin.quick_actions[0]?.id;
        onSelectOverride(plugin.id, entryId ? { mode: 'entry', entryId } : { mode: 'entry' });
        return;
      }
      onSelectOverride(plugin.id, { mode });
    };

    return (
      <div className="compact-plugin-mode" data-plugin-popover-view="mode">
        <div
          className="compact-plugin-mode-list"
          role="radiogroup"
          aria-label={i18n('chat.toolbarPluginModeAria', 'Click action for {{name}}', { name: plugin.name })}
        >
          {options.map((opt) => {
            const isSelected = selectedMode === opt.mode;
            return (
              <div key={opt.mode} className="compact-plugin-mode-group">
                <button
                  type="button"
                  role="radio"
                  aria-checked={isSelected}
                  disabled={opt.disabled}
                  data-plugin-mode={opt.mode}
                  className={`compact-plugin-mode-opt${isSelected ? ' is-selected' : ''}`}
                  onClick={() => chooseMode(opt.mode)}
                >
                  <span className="compact-plugin-mode-main">
                    <span className="compact-plugin-mode-title">{opt.title}</span>
                    <span className="compact-plugin-mode-sub">{opt.sub}</span>
                  </span>
                  <span className="compact-plugin-mode-dot" aria-hidden="true" />
                </button>
                {opt.mode === 'entry' && isSelected && plugin.quick_actions.length > 0 ? (
                  <div className="compact-plugin-sub-entries" role="group">
                    {plugin.quick_actions.map((action) => {
                      const activeChip = selectedEntryId === action.id;
                      return (
                        <button
                          key={action.id}
                          type="button"
                          data-plugin-sub-entry={action.id}
                          className={`compact-plugin-sub-chip${activeChip ? ' is-on' : ''}`}
                          aria-pressed={activeChip}
                          onClick={() => onSelectOverride(plugin.id, { mode: 'entry', entryId: action.id })}
                        >
                          {action.name}
                        </button>
                      );
                    })}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
        <div className="compact-plugin-pop-foot">
          <span className="compact-plugin-pop-hint">
            {i18n('chat.toolbarPluginModeHint', 'Right-click the orb anytime')}
          </span>
          <button
            type="button"
            className="nk-btn nk-btn--tonal nk-btn--sm compact-plugin-pop-open-panel"
            data-plugin-popover-action="open-panel"
            onClick={() => onOpenPanel(plugin.id)}
          >
            <NekoIcon name="external" className="compact-plugin-pop-btn-icon" />
            <span>
              {plugin.has_panel
                ? i18n('chat.toolbarPluginOpenPanel', 'Full panel')
                : i18n('chat.toolbarPluginOpenDetail', 'Plugin details')}
            </span>
          </button>
        </div>
      </div>
    );
  }

  // ── 「快捷面板」视图 ──
  const showNekoPowerCta = !nekopowerEnabled || feedback?.code === 'nekopower_disabled';
  const showStartPluginCta = !showNekoPowerCta && feedback?.code === 'plugin_not_running';
  const showAttentionCta = !showNekoPowerCta && (needsAttention || feedback?.code === 'plugin_needs_attention');

  const bannerTone: CompactPluginFeedback['tone'] | null = feedback
    ? feedback.tone
    : showNekoPowerCta || showAttentionCta
      ? 'warn'
      : null;
  const bannerMessage = feedback?.message
    || (showNekoPowerCta
      ? i18n('chat.toolbarPluginNekoPowerOff', 'NekoPower is turned off')
      : showAttentionCta
        ? i18n('chat.toolbarPluginNeedsAttention', 'This plugin needs attention in the console')
        : '');

  return (
    <div className="compact-plugin-quick" data-plugin-popover-view="quick">
      {plugin.quick_actions.length > 0 ? (
        <div
          className="compact-plugin-qa-grid"
          data-cols={plugin.quick_actions.length <= 2 ? '2' : '3'}
          role="group"
          aria-label={i18n('chat.toolbarPluginQuickActionsAria', '{{name}} quick actions', { name: plugin.name })}
        >
          {plugin.quick_actions.map((action, index) => {
            const busy = busyEntries.has(`${plugin.id}:${action.id}`);
            return (
              <button
                key={action.id}
                ref={(node) => { qaButtonsRef.current[index] = node; }}
                type="button"
                className={`compact-tool-pop-cell compact-plugin-qa-cell${busy ? ' is-busy' : ''}`}
                data-plugin-qa-id={action.id}
                title={action.description || action.name}
                disabled={busy}
                aria-busy={busy || undefined}
                onClick={() => onRunQuickAction(plugin.id, action.id)}
                onKeyDown={event => handleQaKeyDown(index, event)}
              >
                <NekoIcon
                  name={resolveQuickActionIcon(action.icon)}
                  entry
                  className="compact-tool-pop-cell-icon compact-plugin-qa-icon"
                />
                <span className="compact-tool-pop-cell-label">{action.name}</span>
              </button>
            );
          })}
        </div>
      ) : (
        <div className="compact-plugin-pop-empty">
          {plugin.short_description
            || plugin.description
            || i18n('chat.toolbarPluginNoQuickActions', 'No quick actions available for this plugin.')}
        </div>
      )}

      {bannerTone && bannerMessage ? (
        <div
          className={`compact-plugin-pop-feedback is-${bannerTone}`}
          role="status"
          aria-live="polite"
        >
          <span className="compact-plugin-pop-feedback-text">{bannerMessage}</span>
          {showNekoPowerCta ? (
            <button
              type="button"
              className="nk-btn nk-btn--primary nk-btn--sm compact-plugin-pop-cta"
              data-plugin-popover-action="enable-nekopower"
              disabled={enablingNekoPower}
              onClick={onEnableNekoPower}
            >
              {enablingNekoPower
                ? i18n('chat.toolbarPluginEnablingNekoPower', 'Enabling…')
                : i18n('chat.toolbarPluginEnableNekoPower', 'Turn on NekoPower')}
            </button>
          ) : showStartPluginCta ? (
            <button
              type="button"
              className="nk-btn nk-btn--primary nk-btn--sm compact-plugin-pop-cta"
              data-plugin-popover-action="start-plugin"
              disabled={toggling}
              onClick={() => onTogglePlugin(plugin.id, true)}
            >
              {toggling
                ? i18n('chat.toolbarPluginStatusSwitching', 'Switching…')
                : i18n('chat.toolbarPluginStartNow', 'Start now')}
            </button>
          ) : showAttentionCta ? (
            <button
              type="button"
              className="nk-btn nk-btn--tonal nk-btn--sm compact-plugin-pop-cta"
              data-plugin-popover-action="open-console"
              onClick={() => onOpenPanel(plugin.id)}
            >
              {i18n('chat.toolbarPluginOpenConsole', 'Open console')}
            </button>
          ) : null}
        </div>
      ) : null}

      <div className="compact-plugin-pop-foot">
        <label className="compact-plugin-pop-switch">
          <input
            type="checkbox"
            className="nk-switch compact-plugin-pop-switch-input"
            checked={running}
            disabled={toggling || !nekopowerEnabled || needsAttention}
            aria-label={i18n('chat.toolbarPluginToggleAria', 'Toggle {{name}}', { name: plugin.name })}
            onChange={event => onTogglePlugin(plugin.id, event.target.checked)}
          />
          <span className="compact-plugin-pop-status">
            {formatPluginStatusText(plugin.status, toggling)}
          </span>
        </label>
        <button
          type="button"
          className="nk-btn nk-btn--tonal nk-btn--sm compact-plugin-pop-open-panel"
          data-plugin-popover-action="open-panel"
          onClick={() => onOpenPanel(plugin.id)}
        >
          <NekoIcon name="external" className="compact-plugin-pop-btn-icon" />
          <span>
            {plugin.has_panel
              ? i18n('chat.toolbarPluginOpenPanel', 'Full panel')
              : i18n('chat.toolbarPluginOpenDetail', 'Plugin details')}
          </span>
        </button>
      </div>
    </div>
  );
}
