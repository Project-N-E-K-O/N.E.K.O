import type { AvatarToolId } from '../avatar-tools/selection';

export const COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS = 560;
export const COMPACT_MANAGER_NO_SLOTS: AvatarToolId[] = [];
// 玻璃离屏幕（桌面端是工作区）底边至少留这么多，往下长才算放得下
export const COMPACT_GROW_EDGE_GAP = 8;
export const COMPACT_GEOMETRY_REFRESH_THROTTLE_MS = 90;
// 条比这还窄时，打了字以后加号不挪出来（文字区太挤）
export const COMPACT_PLUS_OUT_MIN_WIDTH = 220;
// 同一次点击被页面和桌面壳各报一次时只算一次
export const COMPACT_TOOL_DRAWER_TOGGLE_DEDUPE_MS = 250;
export const COMPACT_SURFACE_RESIZE_MIN_WIDTH = 180;
// compact 对话条默认/初始宽度（无法从 rect/CSS 量到时的回退值）。与 resize 下限解耦：
// 减小最短宽度只动 RESIZE_MIN_WIDTH，默认仍是这个值，保证「默认宽度不变」。
export const COMPACT_SURFACE_DEFAULT_WIDTH = 430;
export const COMPACT_SURFACE_RESIZE_MOBILE_MIN_WIDTH = 180;
export const COMPACT_SURFACE_RESIZE_MAX_WIDTH = 720;
export const COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER = 32;
export const COMPACT_SURFACE_RESIZE_MOBILE_VIEWPORT_GUTTER = 16;
