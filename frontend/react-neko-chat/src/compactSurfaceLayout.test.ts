import { describe, expect, it } from 'vitest';
import {
  COMPACT_ATTACHMENT_ROW_HEIGHT,
  COMPACT_DRAWER_CELL_MIN_WIDTH,
  COMPACT_DRAWER_PAD_X,
  COMPACT_DRAWER_PROPS_LEAD,
  COMPACT_DRAWER_ROW_HEIGHT,
  COMPACT_SURFACE_LINE_HEIGHT,
  COMPACT_SURFACE_ROW_HEIGHT,
  chooseCompactChoicePlacement,
  chooseCompactStackSide,
  chooseCompactDrawerGrowDirection,
  chooseCompactGrowDirection,
  getCompactDrawerCellPlacement,
  getCompactDrawerGrid,
  getCompactDrawerHeight,
  getCompactSurfaceGeometry,
  getCompactTextBlockHeight,
  getNextCompactSpeechPosition,
} from './compactSurfaceLayout';

// 抽屉里一共七样工具（截图、道具、翻译、点歌、导入图片、导出、选项模式）
const TOOL_COUNT = 7;

describe('compact tool drawer wrapping', () => {
  it.each([
    [430, 7, 1],
    // 桌面聊天窗：窗口 440、条 408。七样工具一行放得下，不把最后一样单独掉到第二行
    [408, 7, 1],
    [260, 4, 2],
    [180, 2, 4],
  ])('at %ipx lays the seven tools out as %i columns × %i rows', (width, cols, rows) => {
    const grid = getCompactDrawerGrid(width, TOOL_COUNT);
    expect(grid.cols).toBe(cols);
    expect(grid.rows).toBe(rows);
    expect(grid.cellWidth).toBeGreaterThanOrEqual(COMPACT_DRAWER_CELL_MIN_WIDTH);
  });

  it.each([430, 360, 300, 260, 220, 180, 120])(
    'at %ipx every tool sits inside the drawer width (wraps instead of scrolling sideways)',
    (width) => {
      const grid = getCompactDrawerGrid(width, TOOL_COUNT);
      const seen = new Set<string>();
      for (let index = 0; index < TOOL_COUNT; index += 1) {
        const cell = getCompactDrawerCellPlacement(grid, index, 'down');
        expect(cell.x).toBeGreaterThanOrEqual(COMPACT_DRAWER_PAD_X);
        expect(cell.x + grid.cellWidth).toBeLessThanOrEqual(Math.max(width, COMPACT_DRAWER_CELL_MIN_WIDTH + 2 * COMPACT_DRAWER_PAD_X) - COMPACT_DRAWER_PAD_X + 0.001);
        expect(cell.row).toBeLessThan(grid.rows);
        const key = `${cell.row}:${cell.col}`;
        expect(seen.has(key)).toBe(false);
        seen.add(key);
      }
      expect(grid.cols * grid.rows).toBeGreaterThanOrEqual(TOOL_COUNT);
    },
  );

  it('leaves room on the props page for the back arrow', () => {
    const grid = getCompactDrawerGrid(430, 4, COMPACT_DRAWER_PROPS_LEAD);
    const first = getCompactDrawerCellPlacement(grid, 0, 'down');
    expect(first.x).toBe(COMPACT_DRAWER_PAD_X + COMPACT_DRAWER_PROPS_LEAD);
    expect(grid.cellWidth * grid.cols).toBeCloseTo(430 - 2 * COMPACT_DRAWER_PAD_X - COMPACT_DRAWER_PROPS_LEAD);
  });

  it('grows the drawer height by whole rows and keeps the pads for each direction', () => {
    expect(getCompactDrawerHeight(getCompactDrawerGrid(430, TOOL_COUNT), 'down')).toBe(2 + COMPACT_DRAWER_ROW_HEIGHT + 10);
    expect(getCompactDrawerHeight(getCompactDrawerGrid(260, TOOL_COUNT), 'down')).toBe(2 + 2 * COMPACT_DRAWER_ROW_HEIGHT + 10);
    // 往上长时上面让开历史把手
    expect(getCompactDrawerHeight(getCompactDrawerGrid(260, TOOL_COUNT), 'up')).toBe(16 + 2 * COMPACT_DRAWER_ROW_HEIGHT + 2);
  });

  it('staggers cells out from the plus side (bottom-right first)', () => {
    const grid = getCompactDrawerGrid(260, TOOL_COUNT);
    const orders = Array.from({ length: TOOL_COUNT }, (_, index) => getCompactDrawerCellPlacement(grid, index, 'down').order);
    // 4 列 × 2 行：第一行最右（第 4 格）和第二行最后一格（第 7 格）离加号最近，第一格最远
    expect(orders[0]).toBe(Math.max(...orders));
    expect(orders[3]).toBe(1);
    expect(orders[6]).toBe(1);
    expect(orders[4]).toBeGreaterThan(orders[6]);
  });
});

describe('compact surface geometry', () => {
  it('caps typed text at five rows', () => {
    expect(getCompactTextBlockHeight(1)).toBe(COMPACT_SURFACE_ROW_HEIGHT);
    expect(getCompactTextBlockHeight(3)).toBe(COMPACT_SURFACE_ROW_HEIGHT + 2 * COMPACT_SURFACE_LINE_HEIGHT);
    expect(getCompactTextBlockHeight(9)).toBe(getCompactTextBlockHeight(5));
  });

  it('grows attachments and the drawer below the anchor line without moving the shell', () => {
    const drawerHeight = 68;
    const geometry = getCompactSurfaceGeometry({
      inputRows: 1,
      speechExpandedRows: 0,
      attachmentsVisible: true,
      drawerHeight,
      direction: 'down',
    });
    expect(geometry.frameHeight).toBe(COMPACT_SURFACE_ROW_HEIGHT + COMPACT_ATTACHMENT_ROW_HEIGHT + drawerHeight);
    expect(geometry.down).toBe(COMPACT_ATTACHMENT_ROW_HEIGHT + drawerHeight);
    // 宿主按外框底边摆位置：往下长的那一截不算进外框
    expect(geometry.shellHeight).toBe(COMPACT_SURFACE_ROW_HEIGHT);
    // 从文字往下：附件、抽屉
    expect(geometry.attachmentOffset).toBe(-COMPACT_ATTACHMENT_ROW_HEIGHT);
    expect(geometry.drawerOffset).toBe(-COMPACT_ATTACHMENT_ROW_HEIGHT - drawerHeight);
    // 附件和抽屉不算文字那一侧：这一侧还是一行，球和圆钮在它的两个角上
    expect(geometry.tall).toBe(true);
    expect(geometry.singleRow).toBe(true);
  });

  it('grows everything upward when there is no room below', () => {
    const drawerHeight = 74;
    const geometry = getCompactSurfaceGeometry({
      inputRows: 2,
      speechExpandedRows: 0,
      attachmentsVisible: true,
      drawerHeight,
      direction: 'up',
    });
    const section = COMPACT_SURFACE_ROW_HEIGHT + COMPACT_SURFACE_LINE_HEIGHT;
    expect(geometry.down).toBe(0);
    expect(geometry.shellHeight).toBe(geometry.frameHeight);
    // 从文字往上：附件、抽屉
    expect(geometry.attachmentOffset).toBe(section);
    expect(geometry.drawerOffset).toBe(section + COMPACT_ATTACHMENT_ROW_HEIGHT);
    // 草稿两行：文字那一侧不止一行
    expect(geometry.singleRow).toBe(false);
  });

  it('uses the taller of typed text and her expanded speech (speech capped at six rows)', () => {
    const geometry = getCompactSurfaceGeometry({
      inputRows: 2,
      speechExpandedRows: 10,
      attachmentsVisible: false,
      drawerHeight: 0,
      direction: 'down',
    });
    expect(geometry.sectionHeight).toBe(COMPACT_SURFACE_ROW_HEIGHT + 5 * COMPACT_SURFACE_LINE_HEIGHT);
    expect(geometry.tall).toBe(true);
    expect(geometry.singleRow).toBe(false);
  });

  it('grows down only when the space below fits', () => {
    expect(chooseCompactGrowDirection(200, 200)).toBe('down');
    expect(chooseCompactGrowDirection(199, 200)).toBe('up');
  });

  it('opens the drawer upward when the attachments row and the drawer together do not fit below', () => {
    const tools = getCompactDrawerGrid(430, 7);
    const drawer = getCompactDrawerHeight(tools, 'down');
    // 只有抽屉：放得下就往下
    expect(chooseCompactDrawerGrowDirection(drawer, { attachmentsVisible: false, drawerGrids: [tools] })).toBe('down');
    // 已经有一行附件：附件 + 抽屉一起算，放不下就整块往上（不能只看附件当初那 70px）
    expect(chooseCompactDrawerGrowDirection(drawer + COMPACT_ATTACHMENT_ROW_HEIGHT - 1, {
      attachmentsVisible: true,
      drawerGrids: [tools],
    })).toBe('up');
    expect(chooseCompactDrawerGrowDirection(drawer + COMPACT_ATTACHMENT_ROW_HEIGHT, {
      attachmentsVisible: true,
      drawerGrids: [tools],
    })).toBe('down');
    // 道具页比工具页高时按高的算，开着翻页不用换方向
    const props = getCompactDrawerGrid(180, 9, COMPACT_DRAWER_PROPS_LEAD);
    expect(getCompactDrawerHeight(props, 'down')).toBeGreaterThan(drawer);
    expect(chooseCompactDrawerGrowDirection(drawer, { attachmentsVisible: false, drawerGrids: [tools, props] })).toBe('up');
  });
});

describe('compact choice placement', () => {
  const base = { requiredBelow: 120, requiredAbove: 120, hysteresis: 24 };

  it('prefers below the bar whenever it fits', () => {
    expect(chooseCompactChoicePlacement({ ...base, current: null, availableBelow: 120, availableAbove: 600 })).toBe('below');
  });

  it('goes above only when below does not fit but above does', () => {
    expect(chooseCompactChoicePlacement({ ...base, current: null, availableBelow: 119, availableAbove: 300 })).toBe('above');
  });

  it('picks the roomier side when neither fits', () => {
    expect(chooseCompactChoicePlacement({ ...base, current: null, availableBelow: 100, availableAbove: 60 })).toBe('below');
    expect(chooseCompactChoicePlacement({ ...base, current: null, availableBelow: 40, availableAbove: 90 })).toBe('above');
  });

  it('stays above until below fits with 24px to spare (no flip-flopping on the edge)', () => {
    expect(chooseCompactChoicePlacement({ ...base, current: 'above', availableBelow: 120, availableAbove: 300 })).toBe('above');
    expect(chooseCompactChoicePlacement({ ...base, current: 'above', availableBelow: 143, availableAbove: 300 })).toBe('above');
    expect(chooseCompactChoicePlacement({ ...base, current: 'above', availableBelow: 144, availableAbove: 300 })).toBe('below');
  });

  it('stays below while below still fits', () => {
    expect(chooseCompactChoicePlacement({ ...base, current: 'below', availableBelow: 120, availableAbove: 900 })).toBe('below');
    expect(chooseCompactChoicePlacement({ ...base, current: 'below', availableBelow: 119, availableAbove: 900 })).toBe('above');
  });
});

describe('side of the bar for the history, the export preview and the cards', () => {
  it('stays above while there is room for a card, even when below is roomier', () => {
    expect(chooseCompactStackSide({ current: 'above', availableAbove: 220, availableBelow: 900 })).toBe('above');
  });

  it('goes below only when above is too low and below is clearly roomier', () => {
    expect(chooseCompactStackSide({ current: 'above', availableAbove: 219, availableBelow: 400 })).toBe('below');
    expect(chooseCompactStackSide({ current: 'above', availableAbove: 150, availableBelow: 160 })).toBe('above');
    expect(chooseCompactStackSide({ current: 'above', availableAbove: 150, availableBelow: 60 })).toBe('above');
  });

  it('does not flip back and forth on the edge while the bar is dragged', () => {
    expect(chooseCompactStackSide({ current: 'below', availableAbove: 230, availableBelow: 400 })).toBe('below');
    expect(chooseCompactStackSide({ current: 'below', availableAbove: 244, availableBelow: 400 })).toBe('above');
    expect(chooseCompactStackSide({ current: 'below', availableAbove: 160, availableBelow: 150 })).toBe('below');
    expect(chooseCompactStackSide({ current: 'below', availableAbove: 174, availableBelow: 150 })).toBe('above');
  });
});

describe('compact speech position', () => {
  const idle = { typing: false, live: false, speaking: false, afterSend: false };

  it('moves an old line out of the way when the user starts typing, and her live line to the ticker', () => {
    expect(getNextCompactSpeechPosition('inline', { ...idle, typing: true })).toEqual({ position: 'lifted' });
    expect(getNextCompactSpeechPosition('inline', { ...idle, typing: true, live: true, speaking: true })).toEqual({ position: 'ticker' });
  });

  it('fades the ticker three seconds after she stops, unless it is expanded', () => {
    expect(getNextCompactSpeechPosition('ticker', { ...idle, typing: true })).toEqual({ position: 'tickerGone' });
    expect(getNextCompactSpeechPosition('ticker', { ...idle, typing: true, expanded: true })).toEqual({ position: 'ticker' });
  });

  it('keeps the old line away right after sending (it does not flash back into the bar)', () => {
    const afterSend = { ...idle, afterSend: true };
    expect(getNextCompactSpeechPosition('inline', afterSend)).toEqual({ position: 'lifted' });
    expect(getNextCompactSpeechPosition('lifted', afterSend)).toEqual({ position: 'lifted' });
    expect(getNextCompactSpeechPosition('ticker', afterSend)).toEqual({ position: 'tickerGone' });
    expect(getNextCompactSpeechPosition('tickerGone', afterSend)).toEqual({ position: 'tickerGone' });
  });

  it('brings a faded ticker back in place instead of flying down from the top edge', () => {
    expect(getNextCompactSpeechPosition('tickerGone', idle)).toEqual({ position: 'inline', snapFrom: 'lifted' });
    expect(getNextCompactSpeechPosition('lifted', { ...idle, typing: true, live: true, speaking: true }))
      .toEqual({ position: 'ticker', snapFrom: 'tickerGone' });
  });
});
