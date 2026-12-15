// compact 聊天条的几何：纯函数，方便单测。
//
// 「锚线」是文字那一行的底边。玻璃（.compact-chat-surface-frame）以锚线为界：
//   往上长：多行打字（最多 5 行）、她的话展开成全文（最多 6 行）。
//   往下长：图片附件（下方放不下时改成往上长）。
// 工具和道具的按钮挂在玻璃外面，不算进玻璃的高度，摆法在 compactToolbarGeometry.ts。
// 毛线球、右边圆钮、小麦克风、小加号都钉在文字那一行上，玻璃往哪边长它们都不动。
// 外框（.compact-chat-surface-shell）的底边就是锚线：宿主按外框的底边摆位置，所以往下长的那一截不算进外框。

export const COMPACT_SURFACE_ROW_HEIGHT = 54;
export const COMPACT_SURFACE_LINE_HEIGHT = 22;
export const COMPACT_INPUT_MAX_ROWS = 5;
export const COMPACT_SPEECH_MAX_ROWS = 6;
export const COMPACT_ATTACHMENT_ROW_HEIGHT = 70;
export type CompactGrowDirection = 'down' | 'up';

export function getCompactTextBlockHeight(rows: number): number {
  const clamped = Math.max(1, Math.min(COMPACT_INPUT_MAX_ROWS, Math.floor(rows) || 1));
  return COMPACT_SURFACE_ROW_HEIGHT + (COMPACT_SURFACE_LINE_HEIGHT * (clamped - 1));
}

export type CompactSurfaceGeometryInput = {
  inputRows: number;
  speechExpandedRows: number; // 0 = 没有在条里展开她的全文
  attachmentsVisible: boolean;
  direction: CompactGrowDirection;
};

export type CompactSurfaceGeometry = {
  textHeight: number;
  sectionHeight: number;
  attachmentHeight: number;
  frameHeight: number;
  down: number;
  shellHeight: number;
  // 附件相对锚线的位置（bottom 偏移；往下是负的）
  attachmentOffset: number;
  tall: boolean;
};

export function getCompactSurfaceGeometry(input: CompactSurfaceGeometryInput): CompactSurfaceGeometry {
  const textHeight = getCompactTextBlockHeight(input.inputRows);
  const speechRows = Math.max(0, Math.min(COMPACT_SPEECH_MAX_ROWS, Math.floor(input.speechExpandedRows) || 0));
  const speechHeight = speechRows > 0
    ? COMPACT_SURFACE_ROW_HEIGHT + (COMPACT_SURFACE_LINE_HEIGHT * (speechRows - 1))
    : COMPACT_SURFACE_ROW_HEIGHT;
  const sectionHeight = Math.max(textHeight, speechHeight);
  const attachmentHeight = input.attachmentsVisible ? COMPACT_ATTACHMENT_ROW_HEIGHT : 0;
  const down = input.direction === 'down' ? attachmentHeight : 0;
  const frameHeight = sectionHeight + attachmentHeight;
  return {
    textHeight,
    sectionHeight,
    attachmentHeight,
    frameHeight,
    down,
    shellHeight: frameHeight - down,
    attachmentOffset: input.direction === 'down' ? -COMPACT_ATTACHMENT_ROW_HEIGHT : sectionHeight,
    tall: frameHeight > COMPACT_SURFACE_ROW_HEIGHT,
  };
}

// 附加的东西（附件、挂着的按钮）从无到有的那一刻定往哪边长：下方放得下就往下，否则往上。开着的时候不翻。
export function chooseCompactGrowDirection(spaceBelow: number, needed: number): CompactGrowDirection {
  return spaceBelow >= needed ? 'down' : 'up';
}

// 选项放在条的下方还是上方：优先下方；带迟滞，在边界上不来回翻。
export function chooseCompactChoicePlacement(options: {
  current: 'above' | 'below' | null;
  availableBelow: number;
  availableAbove: number;
  requiredBelow: number;
  requiredAbove: number;
  hysteresis: number;
}): 'above' | 'below' {
  const { current, availableBelow, availableAbove, requiredBelow, requiredAbove, hysteresis } = options;
  const fitsBelow = availableBelow >= requiredBelow;
  const fitsAbove = availableAbove >= requiredAbove;
  let next: 'above' | 'below' = fitsBelow
    ? 'below'
    : fitsAbove
      ? 'above'
      : (availableBelow - requiredBelow >= availableAbove - requiredAbove ? 'below' : 'above');
  if (current === 'above' && next === 'below' && fitsAbove && availableBelow < requiredBelow + hysteresis) {
    next = 'above';
  }
  if (current === 'below' && next === 'above' && fitsBelow) {
    next = 'below';
  }
  return next;
}

// 聊天记录、导出预览、剧场记录、询问卡和推荐卡放在条的上方还是下方：平时在上方；上面不到 220（一张询问卡放不下几行）
// 而下面更宽裕，就一起到下方。带迟滞，在边界上不来回翻。
export const COMPACT_STACK_MIN_ABOVE = 220;
export const COMPACT_STACK_HYSTERESIS = 24;

export function chooseCompactStackSide(options: {
  current: 'above' | 'below';
  availableAbove: number;
  availableBelow: number;
}): 'above' | 'below' {
  const { current, availableAbove, availableBelow } = options;
  if (current === 'below') {
    return availableAbove >= COMPACT_STACK_MIN_ABOVE + COMPACT_STACK_HYSTERESIS
      || availableAbove >= availableBelow + COMPACT_STACK_HYSTERESIS
      ? 'above'
      : 'below';
  }
  return availableAbove < COMPACT_STACK_MIN_ABOVE && availableBelow >= availableAbove + COMPACT_STACK_HYSTERESIS
    ? 'below'
    : 'above';
}

// 她的话在条里的位置：
//   inline     条里那一行
//   ticker     缩成一行小字，移到条的上沿外面（她正在说、你在打字）
//   lifted     往上让开、淡出（一句旧话、你在打字；或者刚发出去）
//   tickerGone 上沿的小字淡出（说完 3 秒；或者刚发出去）
export type CompactSpeechPosition = 'inline' | 'ticker' | 'lifted' | 'tickerGone';

export type CompactSpeechStep = { position: CompactSpeechPosition; snapFrom?: CompactSpeechPosition };

export function getNextCompactSpeechPosition(current: CompactSpeechPosition, state: {
  typing: boolean;
  // 她正在说，或者刚说完 3 秒以内
  live: boolean;
  // 她正在说（逐字出来、或者三个点）
  speaking: boolean;
  afterSend: boolean;
  // 上沿的小字正展开着全文：不让它在说完 3 秒时淡掉
  expanded?: boolean;
}): CompactSpeechStep {
  if (state.typing) {
    if (current === 'inline') return { position: state.live ? 'ticker' : 'lifted' };
    // 说完 3 秒：上沿的小字淡出
    if (current === 'ticker' && !state.live && !state.expanded) return { position: 'tickerGone' };
    // 她又开口了：从上沿那里直接出来（不从条里飞上去）
    if (current === 'lifted' && state.speaking) return { position: 'ticker', snapFrom: 'tickerGone' };
    if (current === 'tickerGone' && state.speaking) return { position: 'ticker' };
    return { position: current };
  }
  if (state.afterSend) {
    if (current === 'ticker') return { position: 'tickerGone' };
    if (current === 'inline') return { position: 'lifted' };
    return { position: current };
  }
  if (current === 'ticker') return { position: 'inline' };
  // 上沿的小字已经淡掉：不从上面飞回来，在条里原地淡入
  if (current === 'tickerGone') return { position: 'inline', snapFrom: 'lifted' };
  if (current === 'lifted') return { position: 'inline' };
  return { position: current };
}
