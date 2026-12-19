// compact 聊天条挂着的那一串按钮：有哪些、默认摆哪几个、用户摆了哪几个（存哪、怎么读）。
//
// 一串里混着两种东西：工具（截图、图片……）和互动道具（内置四个，加用户自己做的）。id 放在同一个数组里，
// 先后就是从左到右、先上排后下排。
import { AVATAR_TOOL_DEFINITION_IDS } from '../../avatar-tools/catalog';
import {
  ACTIVE_AVATAR_TOOLS_STORAGE_KEYS,
  DEFAULT_ACTIVE_AVATAR_TOOL_IDS,
  isAvatarToolId,
  type AvatarToolId,
} from '../../avatar-tools/selection';

export const COMPACT_TOOLBAR_TOOL_IDS = [
  'screenshot',
  'import',
  'jukebox',
  'galgame',
  'translate',
  'export',
  'play',
  'watch',
  'sticker',
] as const;
export type CompactToolbarToolId = typeof COMPACT_TOOLBAR_TOOL_IDS[number];
export const COMPACT_PLUGIN_ID_PREFIX = 'plugin:' as const;
export type CompactPluginToolbarItemId = `${typeof COMPACT_PLUGIN_ID_PREFIX}${string}`;
export type CompactToolbarItemId = CompactToolbarToolId | AvatarToolId | CompactPluginToolbarItemId;

export const COMPACT_TOOLBAR_STORAGE_KEY = 'neko.reactChatWindow.compactToolbar';
// 看得见的最多 12 个（两排、每排 6 个）
export const COMPACT_TOOLBAR_MAX_ITEMS = 12;
// 存下来的清单可以比看得见的长：里面有暂时读不出来的自制道具（见 sanitize）。封个顶，坏数据不会无限长
const COMPACT_TOOLBAR_STORED_MAX_ITEMS = 48;

const DEFAULT_TOOL_IDS: CompactToolbarToolId[] = ['screenshot', 'import', 'jukebox', 'galgame'];
const DEFAULT_PROP_IDS: AvatarToolId[] = ['lollipop', 'fist'];
export const DEFAULT_COMPACT_TOOLBAR_IDS: ReadonlyArray<CompactToolbarItemId> = [
  ...DEFAULT_TOOL_IDS,
  ...DEFAULT_PROP_IDS,
];

const TOOL_IDS = new Set<string>(COMPACT_TOOLBAR_TOOL_IDS);
const BUILT_IN_PROP_IDS = new Set<string>(AVATAR_TOOL_DEFINITION_IDS);
// 与后端 main_routers/toolbar_plugins.py 的 valid_toolbar_plugin_id 保持同一口径
const SAFE_TOOLBAR_PLUGIN_ID_RE = /^(?!\.+$)(?!_)[A-Za-z0-9._-]{1,128}$/;

export function isCompactToolbarToolId(value: unknown): value is CompactToolbarToolId {
  return typeof value === 'string' && TOOL_IDS.has(value);
}

export function isSafeToolbarPluginId(value: unknown): value is string {
  return typeof value === 'string' && SAFE_TOOLBAR_PLUGIN_ID_RE.test(value);
}

export function isCompactPluginItemId(value: unknown): value is CompactPluginToolbarItemId {
  if (typeof value !== 'string' || !value.startsWith(COMPACT_PLUGIN_ID_PREFIX)) return false;
  return isSafeToolbarPluginId(value.slice(COMPACT_PLUGIN_ID_PREFIX.length));
}

export function makeCompactPluginItemId(pluginId: string): CompactPluginToolbarItemId {
  return `${COMPACT_PLUGIN_ID_PREFIX}${pluginId}`;
}

export function parseCompactPluginId(value: unknown): string | null {
  if (!isCompactPluginItemId(value)) return null;
  return value.slice(COMPACT_PLUGIN_ID_PREFIX.length);
}

export function isCompactToolbarItemId(value: unknown): value is CompactToolbarItemId {
  return isCompactToolbarToolId(value) || isAvatarToolId(value) || isCompactPluginItemId(value);
}

// 只按形状收：不认识的 id、重复的、不是字符串的丢掉。自制道具的 id 形状对就留着：道具列表是尽力而为的
// （还没读到、某一条校验没过都会缺），缺席不等于删了，画的时候按当时读得到的来
export function sanitizeCompactToolbarIds(value: unknown): CompactToolbarItemId[] | null {
  if (!Array.isArray(value)) return null;
  const next: CompactToolbarItemId[] = [];
  value.forEach((candidate) => {
    if (next.length >= COMPACT_TOOLBAR_STORED_MAX_ITEMS) return;
    if (!isCompactToolbarItemId(candidate) || next.includes(candidate)) return;
    next.push(candidate);
  });
  // 一个认识的都没有（存坏了，或者是以后的版本写的）：当作没存过
  return next.length > 0 ? next : null;
}

function readStoredJson(key: string): unknown {
  try {
    const raw = window.localStorage?.getItem(key);
    return raw === null || typeof raw === 'undefined' ? null : JSON.parse(raw);
  } catch {
    return null;
  }
}

export function readStoredCompactToolbarIds(): CompactToolbarItemId[] | null {
  if (typeof window === 'undefined') return null;
  return sanitizeCompactToolbarIds(readStoredJson(COMPACT_TOOLBAR_STORAGE_KEY));
}

export function persistCompactToolbarIds(ids: ReadonlyArray<CompactToolbarItemId>) {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage?.setItem(COMPACT_TOOLBAR_STORAGE_KEY, JSON.stringify(ids));
  } catch {
    // 存不了（隐私模式、满了）：这一次打开里照样按改过的来
  }
}

// 没自己摆过的人看到的：默认六个。以前改过快捷道具的，用他自己选的那几个换掉默认的两个道具。
// 以前那把钥匙（快捷道具，最多 3 个）不再往里存、也不删：full 第一次打开时还要从它继承一次。
// 只有自制道具确定删掉了时从里面摘掉那一个（useCompactToolbar 的 forget），和以前一样
export function getInitialCompactToolbarIds(): CompactToolbarItemId[] {
  if (typeof window === 'undefined') return [...DEFAULT_COMPACT_TOOLBAR_IDS];
  const legacy = readStoredJson(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.compact);
  if (!Array.isArray(legacy)) return [...DEFAULT_COMPACT_TOOLBAR_IDS];
  const props = [...new Set(legacy.filter(isAvatarToolId))];
  const untouched = props.length === DEFAULT_ACTIVE_AVATAR_TOOL_IDS.length
    && props.every((id, index) => id === DEFAULT_ACTIVE_AVATAR_TOOL_IDS[index]);
  // 一个认识的都没有、但原来就不是空的：是坏数据，不是「他全卸下来了」
  if (untouched || (props.length === 0 && legacy.length > 0)) return [...DEFAULT_COMPACT_TOOLBAR_IDS];
  return [...DEFAULT_TOOL_IDS, ...props];
}

// 用户改的是「交给他整理的那几个」（shown）。存着、但没交给他的（自制道具暂时读不出来；读出来了又排在 12 个以外）
// 不是他拿掉的，接在后面存着
export function mergeHiddenCompactToolbarIds(
  nextVisible: ReadonlyArray<CompactToolbarItemId>,
  previous: ReadonlyArray<CompactToolbarItemId>,
  shown: ReadonlyArray<CompactToolbarItemId>,
): CompactToolbarItemId[] {
  const hidden = previous.filter(id => !shown.includes(id) && !nextVisible.includes(id));
  return [...nextVisible, ...hidden].slice(0, COMPACT_TOOLBAR_STORED_MAX_ITEMS);
}

// 候选的固定顺序：工具、内置道具、自制道具、已安装插件（插件按服务端先后）
export function sortCompactToolbarCandidates(ids: ReadonlyArray<CompactToolbarItemId>): CompactToolbarItemId[] {
  const rank = (id: CompactToolbarItemId) => {
    if (isCompactToolbarToolId(id)) return COMPACT_TOOLBAR_TOOL_IDS.indexOf(id);
    if (BUILT_IN_PROP_IDS.has(id)) return 100 + AVATAR_TOOL_DEFINITION_IDS.indexOf(id as typeof AVATAR_TOOL_DEFINITION_IDS[number]);
    if (isCompactPluginItemId(id)) return 2000;
    return 1000;
  };
  return ids
    .map((id, index) => ({ id, index }))
    .sort((left, right) => rank(left.id) - rank(right.id) || left.index - right.index)
    .map(entry => entry.id);
}

// ── 新手引导 ──────────────────────────────────────────────────────────────
// 引导要指着某几个说话，用户可能把它们拿掉了：引导开着这一串的时候临时补上，收起来就还是用户自己的那一串。
// 只影响画出来的，从不写进用户的清单。
export const DAILY_GUIDE_TOOLBAR_IDS: ReadonlyArray<CompactToolbarItemId> = ['galgame', 'lollipop', 'fist', 'hammer'];
export const CLICK_GUIDE_TOOLBAR_IDS: ReadonlyArray<CompactToolbarItemId> = [
  'screenshot', 'lollipop', 'translate', 'jukebox', 'import', 'export', 'galgame',
];

export type CompactToolbarGuide = {
  required: ReadonlyArray<CompactToolbarItemId>;
  // 这一步正在讲的那一个：条太窄、放不下全部时它也要露着
  focus?: CompactToolbarItemId;
};

// 引导打开这一串时带的理由（宿主接口原样传下来）。点击引导一步讲一个，理由里写着讲的是哪个：click-guide:translate
export function resolveCompactToolbarGuide(reason: string): CompactToolbarGuide | null {
  if (/-end$/.test(reason)) return null;
  if (reason.startsWith('click-guide')) {
    const name = reason.slice('click-guide'.length).replace(/^:/, '');
    const focus = name === 'avatar' ? CLICK_GUIDE_TOOLBAR_IDS.find(isAvatarToolId) : name;
    return {
      required: CLICK_GUIDE_TOOLBAR_IDS,
      focus: isCompactToolbarItemId(focus) ? focus : undefined,
    };
  }
  if (reason.startsWith('avatar-floating-guide') || reason.startsWith('externalized-chat-guide')) {
    return { required: DAILY_GUIDE_TOOLBAR_IDS };
  }
  return null;
}

// 用户的那一串 + 引导要的。先后尽量不动：缺的接在后面；超过上限就从后往前把引导不要的挪到最后，
// 它们和平时条太窄一样收在小加号里，不会凭空不见，手上正拿着的也不会因此被放下。
// visibleLimit 是条现在放得下几个：引导要的排到放得下的那一段里
export function applyCompactToolbarGuide(
  ids: ReadonlyArray<CompactToolbarItemId>,
  guide: CompactToolbarGuide,
  visibleLimit: number,
): CompactToolbarItemId[] {
  const limit = Math.max(1, Math.min(COMPACT_TOOLBAR_MAX_ITEMS, Math.floor(visibleLimit)));
  const required = new Set<CompactToolbarItemId>(guide.required);
  const next = [...ids, ...guide.required.filter(id => !ids.includes(id))];
  const stowed: CompactToolbarItemId[] = [];
  for (let index = next.length - 1; index >= 0 && next.length > limit; index -= 1) {
    if (!required.has(next[index])) stowed.unshift(...next.splice(index, 1));
  }
  const focusIndex = guide.focus ? next.indexOf(guide.focus) : -1;
  if (guide.focus && focusIndex >= limit) {
    next.splice(focusIndex, 1);
    next.splice(limit - 1, 0, guide.focus);
  }
  return [...next, ...stowed];
}
