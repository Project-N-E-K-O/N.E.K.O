import { beforeEach, describe, expect, it } from 'vitest';
import { ACTIVE_AVATAR_TOOLS_STORAGE_KEYS } from '../../avatar-tools/selection';
import {
  applyCompactToolbarGuide,
  CLICK_GUIDE_TOOLBAR_IDS,
  COMPACT_TOOLBAR_STORAGE_KEY,
  COMPACT_TOOLBAR_TOOL_IDS,
  DAILY_GUIDE_TOOLBAR_IDS,
  DEFAULT_COMPACT_TOOLBAR_IDS,
  getInitialCompactToolbarIds,
  isCompactPluginItemId,
  makeCompactPluginItemId,
  mergeHiddenCompactToolbarIds,
  parseCompactPluginId,
  readStoredCompactToolbarIds,
  resolveCompactToolbarGuide,
  sortCompactToolbarCandidates,
  type CompactToolbarItemId,
} from './compactToolbarItems';

const LOCAL_A = 'local-12345678-1234-4123-8123-123456789abc' as const;
const LOCAL_B = 'local-12345678-1234-4123-8123-123456789abd' as const;
const LEGACY_KEY = ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.compact;

beforeEach(() => {
  window.localStorage.removeItem(COMPACT_TOOLBAR_STORAGE_KEY);
  window.localStorage.removeItem(LEGACY_KEY);
});

describe('compact toolbar list', () => {
  it('starts with six: screenshot, image, music, ideas, lollipop, cat paw', () => {
    expect(getInitialCompactToolbarIds()).toEqual(['screenshot', 'import', 'jukebox', 'galgame', 'lollipop', 'fist']);
    expect(readStoredCompactToolbarIds()).toBeNull();
  });

  it('offers the expected tools in candidate order and never adds theater or defaults', () => {
    expect([...COMPACT_TOOLBAR_TOOL_IDS]).toEqual([
      'screenshot', 'import', 'jukebox', 'galgame', 'translate', 'export', 'play', 'watch', 'sticker',
    ]);
    expect(DEFAULT_COMPACT_TOOLBAR_IDS).toEqual(['screenshot', 'import', 'jukebox', 'galgame', 'lollipop', 'fist']);
  });

  it.each([
    ['not json', '{'],
    ['an object', '{"a":1}'],
    ['null', 'null'],
    ['nothing it knows', '["later-tool", 3, null]'],
    ['an empty list', '[]'],
  ])('reads %s as never arranged', (_name, raw) => {
    window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, raw);
    expect(readStoredCompactToolbarIds()).toBeNull();
  });

  it('drops what it does not know and repeats, keeps the order and the props it cannot read right now', () => {
    window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, JSON.stringify(
      ['fist', 'later-tool', 'screenshot', 'fist', 7, LOCAL_A, 'local-nope'],
    ));
    expect(readStoredCompactToolbarIds()).toEqual(['fist', 'screenshot', LOCAL_A]);
  });

  it('does not let a runaway stored list grow without end', () => {
    const many = Array.from({ length: 80 }, (_unused, index) => (
      `local-12345678-1234-4123-8123-${String(index).padStart(12, '0')}`
    ));
    window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, JSON.stringify(many));
    expect(readStoredCompactToolbarIds()).toHaveLength(48);
  });
});

describe('people who already picked quick props', () => {
  it.each([
    ['their own picks replace the two default props', ['hammer', LOCAL_A, 'fist'], ['hammer', LOCAL_A, 'fist']],
    ['all props taken off stays that way', [], []],
    ['untouched defaults stay the default six', ['lollipop', 'fist', 'hammer'], ['lollipop', 'fist']],
    ['unknown entries are skipped', ['rps', 'later-prop'], ['rps']],
    ['a broken list is not "all taken off"', ['later-prop', 4], ['lollipop', 'fist']],
  ])('%s', (_name, legacy, props) => {
    const raw = JSON.stringify(legacy);
    window.localStorage.setItem(LEGACY_KEY, raw);
    expect(getInitialCompactToolbarIds()).toEqual(['screenshot', 'import', 'jukebox', 'galgame', ...props]);
    // 那把旧钥匙只读：full 形态还要从它继承一次
    expect(window.localStorage.getItem(LEGACY_KEY)).toBe(raw);
    expect(window.localStorage.getItem(COMPACT_TOOLBAR_STORAGE_KEY)).toBeNull();
  });

  it('treats a legacy value that is not a list as never picked', () => {
    window.localStorage.setItem(LEGACY_KEY, '"hammer"');
    expect(getInitialCompactToolbarIds()).toEqual([...DEFAULT_COMPACT_TOOLBAR_IDS]);
  });
});

describe('changing the list', () => {
  it('keeps the self-made props that cannot be read right now behind the visible ones', () => {
    const previous: CompactToolbarItemId[] = [LOCAL_A, 'screenshot', LOCAL_B, 'fist'];
    // 用户拿掉的是看得见的 LOCAL_B：它真的走了；看不见的 LOCAL_A 还留着
    expect(mergeHiddenCompactToolbarIds(['fist', 'screenshot'], previous, ['screenshot', LOCAL_B, 'fist'])).toEqual(['fist', 'screenshot', LOCAL_A]);
    expect(mergeHiddenCompactToolbarIds(['fist'], previous, previous)).toEqual(['fist']);
  });

  it('keeps one that came back but sits past the twelfth place: the user never got to take it off', () => {
    const twelve: CompactToolbarItemId[] = [
      'screenshot', 'import', 'jukebox', 'galgame', 'translate', 'export', 'lollipop', 'fist', 'hammer', 'rps', LOCAL_B,
      'local-12345678-1234-4123-8123-1234567890ff',
    ];
    const swapped = [twelve[1], twelve[0], ...twelve.slice(2)];
    expect(mergeHiddenCompactToolbarIds(swapped, [...twelve, LOCAL_A], twelve)).toEqual([...swapped, LOCAL_A]);
  });

  it('lists what is left in a fixed order: tools, built-in props, self-made props, then plugins in server order', () => {
    expect(sortCompactToolbarCandidates([
      'plugin:web_search', LOCAL_B, 'rps', 'plugin:lifekit', 'export', LOCAL_A, 'screenshot', 'lollipop',
    ])).toEqual([
      'screenshot', 'export', 'lollipop', 'rps', LOCAL_B, LOCAL_A, 'plugin:web_search', 'plugin:lifekit',
    ]);
  });

  it('validates and preserves plugin toolbar ids in storage while rejecting unsafe ids', () => {
    expect(makeCompactPluginItemId('lifekit')).toBe('plugin:lifekit');
    expect(parseCompactPluginId('plugin:lifekit')).toBe('lifekit');
    expect(parseCompactPluginId('screenshot')).toBeNull();
    expect(isCompactPluginItemId('plugin:web_search')).toBe(true);
    expect(isCompactPluginItemId('plugin:_internal')).toBe(false);
    expect(isCompactPluginItemId('plugin:..')).toBe(false);
    expect(isCompactPluginItemId('plugin:bad/id')).toBe(false);

    window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, JSON.stringify([
      'screenshot', 'plugin:lifekit', 'plugin:_secret', 'plugin:..', 'plugin:mcp_adapter', 'plugin:lifekit',
    ]));
    expect(readStoredCompactToolbarIds()).toEqual([
      'screenshot', 'plugin:lifekit', 'plugin:mcp_adapter',
    ]);
  });
});

describe('what the guides need on the bar', () => {
  it.each([
    ['avatar-floating-guide-open-tool-fan', DAILY_GUIDE_TOOLBAR_IDS, undefined],
    ['externalized-chat-guide-open', DAILY_GUIDE_TOOLBAR_IDS, undefined],
    ['click-guide-tools', CLICK_GUIDE_TOOLBAR_IDS, undefined],
    ['click-guide:translate', CLICK_GUIDE_TOOLBAR_IDS, 'translate'],
    ['click-guide:avatar', CLICK_GUIDE_TOOLBAR_IDS, 'lollipop'],
    ['click-guide:later', CLICK_GUIDE_TOOLBAR_IDS, undefined],
  ])('%s', (reason, required, focus) => {
    expect(resolveCompactToolbarGuide(reason)).toEqual({ required, focus });
  });

  it.each(['', 'click-guide-end', 'avatar-floating-guide-end', 'desktop-compact-tool-toggle-click', 'player'])('%s is not a guide', (reason) => {
    expect(resolveCompactToolbarGuide(reason)).toBeNull();
  });

  it('adds only what is missing, at the end', () => {
    expect(applyCompactToolbarGuide(['translate', 'fist'], { required: DAILY_GUIDE_TOOLBAR_IDS }, 12))
      .toEqual(['translate', 'fist', 'galgame', 'lollipop', 'hammer']);
  });

  it('makes room from the back when the bar is full, putting the rest away instead of making it vanish', () => {
    const full: CompactToolbarItemId[] = ['hammer', 'screenshot', 'import', 'jukebox', 'translate', 'export', 'rps', LOCAL_A, LOCAL_B, 'fist'];
    const next = applyCompactToolbarGuide(full, { required: DAILY_GUIDE_TOOLBAR_IDS }, 6);
    for (const id of DAILY_GUIDE_TOOLBAR_IDS) expect(next.slice(0, 6)).toContain(id);
    expect(next.slice(0, 3)).toEqual(['hammer', 'screenshot', 'import']);
    // 放不下的按原来的先后排在后面：收在小加号里，一个都不少
    expect(next.slice(6)).toEqual(['jukebox', 'translate', 'export', 'rps', LOCAL_A, LOCAL_B]);
  });

  it('keeps the one being taught inside the part that shows when the bar holds fewer than the guide lists', () => {
    const next = applyCompactToolbarGuide([...DEFAULT_COMPACT_TOOLBAR_IDS], { required: CLICK_GUIDE_TOOLBAR_IDS, focus: 'export' }, 4);
    expect(next.slice(0, 4)).toContain('export');
  });
});
