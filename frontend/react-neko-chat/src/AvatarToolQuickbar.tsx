import type { MouseEvent as ReactMouseEvent } from 'react';
import { i18n } from './i18n';
import {
  getAvatarToolItemLabel,
  type AvatarToolId,
  type AvatarToolItem,
  type AvatarToolVariantId,
  resolveAvatarToolMenuIconVisual,
  withAvatarToolAssetVersion,
} from './avatarTools';

type AvatarToolQuickbarProps = {
  activeToolIds: AvatarToolId[];
  activeAvatarToolId: string | null;
  availableTools: ReadonlyArray<AvatarToolItem>;
  disabled?: boolean;
  getToolVariant: (toolId: AvatarToolId) => AvatarToolVariantId;
  onToolClick: (tool: AvatarToolItem, event: ReactMouseEvent<HTMLButtonElement>) => void;
  onEditClick: (event: ReactMouseEvent<HTMLButtonElement>) => void;
  // compact 聊天条的工具抽屉里：每颗道具下面带名字（和工具那一排一个样子）
  showLabels?: boolean;
  // compact 聊天条的工具抽屉里：按钮带上命中区域标记（桌面端靠宿主上报的矩形决定哪里能点），给的是区域 id 的前缀
  hitRegionIdPrefix?: string;
};

function getToolLabel(tool: AvatarToolItem): string {
  return getAvatarToolItemLabel(tool);
}

export default function AvatarToolQuickbar({
  activeToolIds,
  activeAvatarToolId,
  availableTools,
  disabled = false,
  getToolVariant,
  onToolClick,
  onEditClick,
  showLabels = false,
  hitRegionIdPrefix,
}: AvatarToolQuickbarProps) {
  const hitRegion = (id: string) => (hitRegionIdPrefix && !disabled ? {
    'data-compact-hit-region': 'true',
    'data-compact-hit-region-id': `${hitRegionIdPrefix}:${id}`,
    'data-compact-hit-region-kind': 'input-tool',
  } : {});
  const availableById = new Map(availableTools.map(tool => [tool.id, tool]));
  const activeTools = activeToolIds
    .map(toolId => availableById.get(toolId))
    .filter((tool): tool is AvatarToolItem => !!tool);

  return (
    <div
      id="composer-avatar-tool-quickbar"
      className="avatar-tool-quickbar"
      role="group"
      aria-label={i18n('chat.avatarToolQuickbarAriaLabel', 'Avatar quick tools')}
      data-avatar-tool-quickbar-empty={activeTools.length === 0 ? 'true' : 'false'}
    >
      <div
        id="composer-tool-popover-compact"
        className="avatar-tool-quickbar-scroll"
      >
        {activeTools.length > 0 ? activeTools.map((tool) => {
          const label = getToolLabel(tool);
          const visual = resolveAvatarToolMenuIconVisual(tool, getToolVariant(tool.id));
          return (
            <button
              key={tool.id}
              className={`composer-icon-button avatar-tool-quickbar-button${activeAvatarToolId === tool.id ? ' is-active' : ''}`}
              type="button"
              data-avatar-tool-id={tool.id}
              aria-label={label}
              aria-pressed={activeAvatarToolId === tool.id}
              data-neko-tooltip={label}
              disabled={disabled}
              {...hitRegion(tool.id)}
              onClick={(event) => onToolClick(tool, event)}
            >
              <img
                className="composer-icon-button-image avatar-tool-quickbar-image"
                src={visual.imagePath}
                style={{
                  transform: `translate(${visual.offsetX}px, ${visual.offsetY}px) scale(${tool.menuIconScale ?? 1})`,
                }}
                alt=""
                aria-hidden="true"
              />
              {showLabels ? <span className="avatar-tool-quickbar-label" aria-hidden="true">{label}</span> : null}
            </button>
          );
        }) : (
          <span className="avatar-tool-quickbar-empty">
            {i18n('chat.avatarToolQuickbarEmpty', 'No quick tools')}
          </span>
        )}
      </div>
      <button
        className="avatar-tool-quickbar-edit"
        type="button"
        aria-label={i18n('chat.avatarToolEdit', 'Edit quick tools')}
        data-neko-tooltip={i18n('chat.avatarToolEdit', 'Edit quick tools')}
        disabled={disabled}
        {...hitRegion('edit')}
        onClick={onEditClick}
      >
        <img
          className="avatar-tool-quickbar-edit-image"
          src={withAvatarToolAssetVersion('/static/assets/avatar-tools/ui/edit.png')}
          alt=""
          aria-hidden="true"
        />
        {showLabels ? (
          <span className="avatar-tool-quickbar-label" aria-hidden="true">
            {i18n('chat.avatarToolEdit', 'Edit quick tools')}
          </span>
        ) : null}
      </button>
    </div>
  );
}
