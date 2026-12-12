// compact 聊天条的工具抽屉：点右边的加号，同一块玻璃往下（放不下就往上）长出一行，七个工具带名字全部排开。
// 条窄了折成两行、三行，不横向滚；只能点开，悬停不展开。
// 格子里只放短名（中文两个字），相邻的名字不会首尾相接；完整的名字在悬停提示里，读屏用宿主给的完整说明。
// 「道具」点了以后这一行横着滑成道具那一排（左边一个返回的小箭头）。
//
// 类名照旧用 compact-input-tool-item / compact-input-tool-item-<id>：新手引导、主题包、桌面壳都按它们找工具。
// 每颗工具都带 data-compact-hit-region：桌面端靠页面上报的矩形判断哪里能点。
import type { CSSProperties, MouseEvent as ReactMouseEvent, ReactNode } from 'react';
import { NekoIcon, type NekoIconName } from './NekoIcon';
import {
  getCompactDrawerCellPlacement,
  type CompactDrawerGrid,
  type CompactGrowDirection,
} from './compactSurfaceLayout';

export type CompactDrawerToolId = 'screenshot' | 'avatar' | 'translate' | 'jukebox' | 'import' | 'export' | 'galgame';

export type CompactDrawerTool = {
  id: CompactDrawerToolId;
  icon: NekoIconName;
  // 格子里的短名
  label: string;
  // 完整的名字（和 full 形态里同一个功能的名字是同一个）：悬停提示里给
  fullName: string;
  ariaLabel: string;
  pressed?: boolean;
  disabled?: boolean;
  extraClassName?: string;
  onClick: (event: ReactMouseEvent<HTMLButtonElement>) => void;
  // 道具那一格有一颗「取消道具」的小叉（选着道具时）
  trailing?: ReactNode;
};

type CompactToolDrawerProps = {
  open: boolean;
  page: 'tools' | 'props';
  direction: CompactGrowDirection;
  grid: CompactDrawerGrid;
  settling: boolean;
  tools: CompactDrawerTool[];
  ariaLabel: string;
  backLabel: string;
  propsGridColumns: number;
  onBack: () => void;
  propsContent: ReactNode;
};

export default function CompactToolDrawer({
  open,
  page,
  direction,
  grid,
  settling,
  tools,
  ariaLabel,
  backLabel,
  propsGridColumns,
  onBack,
  propsContent,
}: CompactToolDrawerProps) {
  const toolsInteractive = open && page === 'tools';
  const propsInteractive = open && page === 'props';
  return (
    <div
      id="compact-input-tool-drawer"
      className="compact-input-tool-drawer"
      role="group"
      aria-label={ariaLabel}
      aria-hidden={open ? undefined : 'true'}
      data-compact-input-tool-drawer-open={open ? 'true' : 'false'}
      data-compact-input-tool-drawer-page={page}
      data-compact-input-tool-drawer-direction={direction}
      data-compact-input-tool-drawer-settling={settling ? 'true' : undefined}
      data-compact-no-drag="true"
    >
      <div className="compact-input-tool-drawer-page compact-input-tool-drawer-page-tools">
        {tools.map((tool, index) => {
          const placement = getCompactDrawerCellPlacement(grid, index, direction);
          const style = {
            '--compact-drawer-cell-x': `${placement.x.toFixed(1)}px`,
            '--compact-drawer-cell-top': `${placement.top}px`,
            '--compact-drawer-cell-width': `${grid.cellWidth.toFixed(1)}px`,
            '--compact-drawer-cell-order': String(placement.order),
          } as CSSProperties;
          const isAvatar = tool.id === 'avatar';
          const button = (
            <button
              className={`composer-tool-btn compact-input-tool-cell${
                isAvatar ? ' composer-emoji-btn' : ` compact-input-tool-item compact-input-tool-item-${tool.id}`
              }${tool.extraClassName ? ` ${tool.extraClassName}` : ''}${tool.pressed ? ' is-active' : ''}`}
              type="button"
              aria-label={tool.ariaLabel}
              aria-pressed={typeof tool.pressed === 'boolean' ? tool.pressed : undefined}
              disabled={tool.disabled || !toolsInteractive}
              tabIndex={toolsInteractive ? 0 : -1}
              data-compact-tool-id={tool.id}
              data-compact-tool-active={tool.pressed ? 'true' : 'false'}
              data-compact-hit-region={toolsInteractive ? 'true' : undefined}
              data-compact-hit-region-id={`input:tool:${tool.id}`}
              data-compact-hit-region-kind="input-tool"
              // 悬停提示里给完整名字；完整名字和格子里的短名是同一个时，只在短名放不下（省略号）时才提示
              data-neko-tooltip={tool.fullName}
              data-neko-tooltip-only-truncated={tool.fullName === tool.label ? '.compact-input-tool-label' : undefined}
              data-neko-tooltip-placement={direction === 'down' ? 'bottom' : 'top'}
              onMouseDown={(event) => event.preventDefault()}
              onClick={tool.onClick}
            >
              <NekoIcon name={tool.icon} className="compact-input-tool-icon" />
              <span className="compact-input-tool-label">{tool.label}</span>
            </button>
          );
          // 每格外面一层管位置。道具这一格的外层带 item 类名：新手引导按 .compact-input-tool-item-avatar > .composer-emoji-btn 找它
          return (
            <div
              key={tool.id}
              className={isAvatar
                ? `compact-input-tool-slot composer-tool-menu compact-input-tool-item compact-input-tool-item-avatar${tool.pressed ? ' is-active' : ''}`
                : 'compact-input-tool-slot'}
              data-compact-tool-id={isAvatar ? tool.id : undefined}
              data-compact-tool-active={isAvatar ? (tool.pressed ? 'true' : 'false') : undefined}
              style={style}
            >
              {button}
              {tool.trailing}
            </div>
          );
        })}
      </div>
      <div
        className="compact-input-tool-drawer-page compact-input-tool-drawer-page-props"
        style={{ '--compact-drawer-props-columns': String(Math.max(1, propsGridColumns)) } as CSSProperties}
        aria-hidden={propsInteractive ? undefined : 'true'}
      >
        <button
          className="compact-input-tool-drawer-back"
          type="button"
          aria-label={backLabel}
          data-neko-tooltip={backLabel}
          disabled={!propsInteractive}
          tabIndex={propsInteractive ? 0 : -1}
          data-compact-hit-region={propsInteractive ? 'true' : undefined}
          data-compact-hit-region-id="input:tool:back"
          data-compact-hit-region-kind="input-tool"
          onMouseDown={(event) => event.preventDefault()}
          onClick={onBack}
        >
          <NekoIcon name="chev-left" className="compact-input-tool-icon" />
        </button>
        {propsContent}
      </div>
    </div>
  );
}
