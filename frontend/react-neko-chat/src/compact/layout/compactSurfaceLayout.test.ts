import { describe, expect, it } from 'vitest';
import {
  COMPACT_ATTACHMENT_ROW_HEIGHT,
  COMPACT_SURFACE_LINE_HEIGHT,
  COMPACT_SURFACE_ROW_HEIGHT,
  chooseCompactChoicePlacement,
  chooseCompactStackSide,
  chooseCompactGrowDirection,
  getCompactSurfaceGeometry,
  getCompactTextBlockHeight,
  getNextCompactSpeechPosition,
} from './compactSurfaceLayout';

describe('compact surface geometry', () => {
  it('caps typed text at five rows', () => {
    expect(getCompactTextBlockHeight(1)).toBe(COMPACT_SURFACE_ROW_HEIGHT);
    expect(getCompactTextBlockHeight(3)).toBe(COMPACT_SURFACE_ROW_HEIGHT + 2 * COMPACT_SURFACE_LINE_HEIGHT);
    expect(getCompactTextBlockHeight(9)).toBe(getCompactTextBlockHeight(5));
  });

  it('grows attachments below the anchor line without moving the shell', () => {
    const geometry = getCompactSurfaceGeometry({
      inputRows: 1,
      speechExpandedRows: 0,
      attachmentsVisible: true,
      direction: 'down',
    });
    expect(geometry.frameHeight).toBe(COMPACT_SURFACE_ROW_HEIGHT + COMPACT_ATTACHMENT_ROW_HEIGHT);
    expect(geometry.down).toBe(COMPACT_ATTACHMENT_ROW_HEIGHT);
    // 宿主按外框底边摆位置：往下长的那一截不算进外框
    expect(geometry.shellHeight).toBe(COMPACT_SURFACE_ROW_HEIGHT);
    expect(geometry.attachmentOffset).toBe(-COMPACT_ATTACHMENT_ROW_HEIGHT);
    expect(geometry.tall).toBe(true);
  });

  it('grows everything upward when there is no room below', () => {
    const geometry = getCompactSurfaceGeometry({
      inputRows: 2,
      speechExpandedRows: 0,
      attachmentsVisible: true,
      direction: 'up',
    });
    const section = COMPACT_SURFACE_ROW_HEIGHT + COMPACT_SURFACE_LINE_HEIGHT;
    expect(geometry.down).toBe(0);
    expect(geometry.shellHeight).toBe(geometry.frameHeight);
    expect(geometry.frameHeight).toBe(section + COMPACT_ATTACHMENT_ROW_HEIGHT);
    expect(geometry.attachmentOffset).toBe(section);
  });

  it('uses the taller of typed text and her expanded speech (speech capped at six rows)', () => {
    const geometry = getCompactSurfaceGeometry({
      inputRows: 2,
      speechExpandedRows: 10,
      attachmentsVisible: false,
      direction: 'down',
    });
    expect(geometry.sectionHeight).toBe(COMPACT_SURFACE_ROW_HEIGHT + 5 * COMPACT_SURFACE_LINE_HEIGHT);
    expect(geometry.tall).toBe(true);
  });

  it('grows down only when the space below fits', () => {
    expect(chooseCompactGrowDirection(200, 200)).toBe('down');
    expect(chooseCompactGrowDirection(199, 200)).toBe('up');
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
