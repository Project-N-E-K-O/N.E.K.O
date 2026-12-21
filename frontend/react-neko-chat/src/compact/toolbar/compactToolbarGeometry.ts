// compact 聊天条挂着的那一串按钮：摆在哪、线和星怎么画。纯函数，不量页面，方便单测。
//
// 坐标：原点在文字那一行底边（「锚线」，见 compactSurfaceLayout.ts）的左端，x 往右、y 往下，单位 CSS 像素。
// 两个主题共用一副骨架：圆钮的位置只跟宽度、个数、往哪边长有关，换主题不挪。
import { COMPACT_SURFACE_ROW_HEIGHT, type CompactGrowDirection } from '../layout/compactSurfaceLayout';

export const TOOLBAR_ORB_SIZE = 42;
export const TOOLBAR_PLUS_SIZE = 28;
// 一排放几颗只看条有多宽：最宽的条上，摆满的 12 个能排成一排
export const TOOLBAR_MAX_COLS = 12;
export const TOOLBAR_MAX_ROWS = 2;

const ORB_R = TOOLBAR_ORB_SIZE / 2;
const PLUS_R = TOOLBAR_PLUS_SIZE / 2;
// 末尾小加号离最后一颗多远；一排里除了间距以外占多宽
const TAIL_GAP = ORB_R + 13 + PLUS_R;
const FIXED_WIDTH = ORB_R + TAIL_GAP + PLUS_R;
const SIDE_PAD = 24;
// 吊线长、两排之间的线长
export const TOOLBAR_HANG_LENGTH = 16;
export const TOOLBAR_LINK_LENGTH = 12;
// 线从聊天条底下拐出来的那一小段；往上长时最低的圆钮离聊天条多远（中间要放得下名字牌）
const HOOK = 12;
const UP_GAP = 32;
// 相邻两颗的中心距跟着条的宽度变：宽裕时 54（两颗之间空 12），条窄了一路挤到 48（空 6），
// 再窄就把这一排的最后一颗换到下一排，剩下的又松开
const MAX_PITCH = 54;
const MIN_PITCH = 48;
// 展开、收起时一颗比一颗晚一拍；一排超过 6 颗就把这一拍匀小，最后一颗不会等太久
const STAGGER_COLS = 6;
// 名字牌挂在最低那颗下面要的地方。屏幕底边放不下它时圆钮照样往下挂，牌子往上贴着圆钮的下沿，
// 最低那颗下面至少留这么多，牌子才不碰到图标
const NAME_TAG_ROOM = 34;
const NAME_TAG_MIN_ROOM = 10;
// 附件缩略图左边的空当里，毛线走在哪（缩略图从 65 开始）
const THUMB_GUTTER = 54;
// 往上挂时离她身边那列圆钮多远（中间还要走一根毛线）
const SIDE_GAP = 10;
// 往上长时星图外面那两颗淡星要的地方
const CHART_ROOM_ABOVE = 34;
// 球在文字那一行里的位置（样式里按钮 46px，离左边 4px）
const BALL = { x: 27, y: -COMPACT_SURFACE_ROW_HEIGHT / 2, r: 23 };
// 星辉：每颗星上下错开多少、多大
const STAR_WANDER = [2, -3, 3, -2, 3, -3];
const STAR_SIZE = [8, 6.5, 7.5, 8, 6.5, 7.5];
const TAIL_STAR_SIZE = 4.6;
const LIT_STAR_SIZE = 13;

export type ToolbarPoint = { x: number; y: number };
export type ToolbarSlot = ToolbarPoint & { index: number; row: 0 | 1; col: number; knotY: number };
export type ToolbarBox = { left: number; top: number; width: number; height: number };
export type ToolbarInsets = { left: number; right: number };
export const NO_TOOLBAR_INSETS: ToolbarInsets = { left: 0, right: 0 };

export type CompactToolbarLayoutInput = {
  width: number;
  count: number;
  direction: CompactGrowDirection;
  // 玻璃在挂着的那一侧的边：往下是玻璃底边（有附件时在锚线下面），往上是玻璃顶边（负数）
  glassEdge: number;
  // 往上长时另外让开多少（条的上沿外面有她那行小字）
  extraGap?: number;
  // 往上长时两头各空出多少：首页上她身边那列圆钮就在那儿，不能压着
  insets?: ToolbarInsets;
  // 往下长时锚线下面还有多少地方：画到的范围不超过它（桌面端会把超出屏幕的窗口整个往回挪）
  roomBelow?: number;
  // 硬摆成几列。只给正在退下去的那张画用：条还在被拉着变宽变窄，旧的摆法得跟着条走，不能停在原来的宽度上
  cols?: number;
};

export type CompactToolbarLayout = {
  // 这一份是照着什么算出来的
  input: CompactToolbarLayoutInput;
  direction: CompactGrowDirection;
  width: number;
  glassEdge: number;
  // 一排放得下几颗；看得见的上限是它的两倍
  capacity: number;
  count: number;
  cols: number;
  // 一排里相邻两颗的中心距；只有一颗时是 0
  pitch: number;
  twoRows: boolean;
  slots: ToolbarSlot[];
  plus: ToolbarSlot;
  insets: ToolbarInsets;
  // 那根线：左右两头、最高处的 y、垂下去多少
  line: { from: number; to: number; top: number; sag: number };
  lowest: number;
  highest: number;
  // 画到的范围（圆钮、线、星、名字牌都在里面）
  box: ToolbarBox;
};

// 一排放得下几颗：按最挤的间距算，条变窄了就少放，至少 1
export function getCompactToolbarCapacity(width: number): number {
  const fits = Math.floor((width - SIDE_PAD - FIXED_WIDTH) / MIN_PITCH) + 1;
  return Math.max(1, Math.min(TOOLBAR_MAX_COLS, fits));
}

export function getCompactToolbarVisibleLimit(width: number): number {
  return getCompactToolbarCapacity(width) * TOOLBAR_MAX_ROWS;
}

export function getCompactToolbarLayout(input: CompactToolbarLayoutInput): CompactToolbarLayout {
  const { width, direction, glassEdge } = input;
  const up = direction === 'up';
  const insets = up ? input.insets ?? NO_TOOLBAR_INSETS : NO_TOOLBAR_INSETS;
  const usable = width - insets.left - insets.right;
  const capacity = getCompactToolbarCapacity(usable);
  const perRow = input.cols && input.cols > 0 ? Math.floor(input.cols) : capacity;
  const count = Math.max(0, Math.min(perRow * TOOLBAR_MAX_ROWS, Math.floor(input.count)));
  const cols = Math.max(1, Math.min(perRow, count));
  const twoRows = count > perRow;
  const room = usable - SIDE_PAD - FIXED_WIDTH;
  const pitch = cols > 1 ? Math.max(0, Math.min(MAX_PITCH, room / (cols - 1))) : 0;
  const sag = twoRows ? 16 : 24;
  const depth = sag + TOOLBAR_HANG_LENGTH + TOOLBAR_ORB_SIZE + (twoRows ? TOOLBAR_LINK_LENGTH + TOOLBAR_ORB_SIZE : 0);
  const top = up ? glassEdge - UP_GAP - Math.max(0, input.extraGap ?? 0) - depth : glassEdge + HOOK;
  const from = up ? insets.left + (insets.left > 0 ? 12 : 16) : BALL.x;
  const to = up ? width - insets.right - 16 : width - 18;
  const line = { from, to, top, sag };
  let firstX = insets.left + (usable - FIXED_WIDTH - (cols - 1) * pitch) / 2 + ORB_R;
  if (!up) firstX = Math.max(firstX, from + HOOK + 0.5);

  const slots: ToolbarSlot[] = [];
  for (let index = 0; index < count; index += 1) {
    const row = index < cols ? 0 : 1;
    const col = row === 0 ? index : index - cols;
    const x = firstX + col * pitch;
    const knotY = getToolbarLineY(line, x);
    slots.push({
      index,
      row,
      col,
      x,
      knotY,
      y: knotY + TOOLBAR_HANG_LENGTH + ORB_R + (row === 1 ? TOOLBAR_ORB_SIZE + TOOLBAR_LINK_LENGTH : 0),
    });
  }
  // 一颗都没有时小加号自己站在第一颗的位置上
  const plusX = count > 0 ? firstX + (cols - 1) * pitch + TAIL_GAP : firstX;
  const plusKnotY = getToolbarLineY(line, plusX);
  const plus: ToolbarSlot = {
    index: count,
    row: 0,
    col: count > 0 ? cols : 0,
    x: plusX,
    knotY: plusKnotY,
    y: plusKnotY + TOOLBAR_HANG_LENGTH + PLUS_R,
  };
  const lowest = Math.max(plus.y + PLUS_R, ...slots.map(slot => slot.y + ORB_R));
  const highest = Math.min(top - 10, ...slots.map(slot => slot.y - ORB_R));
  const boxTop = up ? top - CHART_ROOM_ABOVE : glassEdge;
  const boxBottom = up
    ? glassEdge
    : Math.max(lowest + 2, Math.min(lowest + NAME_TAG_ROOM, input.roomBelow ?? Infinity));
  return {
    input,
    direction,
    width,
    glassEdge,
    capacity,
    count,
    cols: count > 0 ? cols : 0,
    pitch,
    twoRows,
    slots,
    plus,
    insets,
    line,
    lowest,
    highest,
    box: { left: -16, top: boxTop, width: width + 32, height: boxBottom - boxTop },
  };
}

// 第几列的那一颗在展开、收起时排第几拍
export function getToolbarStagger(col: number, cols: number): number {
  return cols > STAGGER_COLS ? (col * (STAGGER_COLS - 1)) / (cols - 1) : col;
}

// 晃的幅度：挨得近了就晃小一点，两排都挂满、相邻两颗对着晃时也碰不到
export function getToolbarSwing(layout: Pick<CompactToolbarLayout, 'pitch' | 'cols'>): number {
  if (layout.cols < 2) return 1;
  return Math.max(0.5, Math.min(1, (layout.pitch - TOOLBAR_ORB_SIZE) / (MAX_PITCH - TOOLBAR_ORB_SIZE)));
}

// 条变宽变窄、这一排放不下了，要换排的那一颗走的路。(dx, dy) 是它出发的地方相对落点在哪儿，返回一路上相对落点的位置。
// 竖的那一段在上排那一头，横的那一段贴着下排的下沿走，中间拐一道弯：不从别的圆钮中间斜着穿过去
const REHANG_DIP = 28;
export function getToolbarRehangPath(dx: number, dy: number, steps = 8): ToolbarPoint[] {
  const control = dy < 0 ? { x: dx, y: REHANG_DIP } : { x: 0, y: dy + REHANG_DIP };
  return Array.from({ length: steps + 1 }, (_unused, index) => {
    const t = index / steps;
    const u = 1 - t;
    return { x: u * u * dx + 2 * u * t * control.x, y: u * u * dy + 2 * u * t * control.y };
  });
}

// 往下挂最少要多少地方（从锚线算起）：拿它和下面的空地比，定往哪边长。
// 名字牌不算进去：为了它翻到上面去，反而会和她身边那列圆钮挤在一起
export function getCompactToolbarDepth(layout: Pick<CompactToolbarLayout, 'lowest'>): number {
  return layout.lowest + NAME_TAG_MIN_ROOM;
}

// 往上挂时两头要空出多少。bar 是聊天条，obstacles 是她身边那列圆钮（都是页面坐标）。
// 那列在条的中间、或者要让掉小半条的，躲不开，就不躲
export function getToolbarInsets(bar: { left: number; right: number }, obstacles: ReadonlyArray<{ left: number; right: number }>): ToolbarInsets {
  const insets = { left: 0, right: 0 };
  const middle = (bar.left + bar.right) / 2;
  const most = (bar.right - bar.left) * 0.3;
  obstacles.forEach((rect) => {
    if (rect.right <= bar.left - 10 || rect.left >= bar.right + 10) return;
    const side = (rect.left + rect.right) / 2 < middle ? 'left' : 'right';
    const need = Math.ceil(side === 'left' ? rect.right - bar.left : bar.right - rect.left) + SIDE_GAP;
    if (need <= most) insets[side] = Math.max(insets[side], need);
  });
  return insets;
}

export function getToolbarLineY(line: CompactToolbarLayout['line'], x: number): number {
  const q = (x - line.from) / (line.to - line.from);
  return line.top + line.sag * (1 - (2 * q - 1) ** 2);
}

function getToolbarLineSlope(line: CompactToolbarLayout['line'], x: number): number {
  const span = line.to - line.from;
  const q = (x - line.from) / span;
  return (-4 * line.sag * (2 * q - 1)) / span;
}

// 离哪一格最近（拖动换位置用）；离哪一格都远返回 -1
export function findNearestToolbarSlot(layout: CompactToolbarLayout, point: ToolbarPoint, reach = 46): number {
  let best = -1;
  let bestDistance = reach;
  layout.slots.forEach((slot) => {
    const distance = Math.hypot(point.x - slot.x, point.y - slot.y);
    if (distance < bestDistance) {
      bestDistance = distance;
      best = slot.index;
    }
  });
  return best;
}

// ── 画 ────────────────────────────────────────────────────────────────────
const f = (value: number) => value.toFixed(1);

export function getStarPath(x: number, y: number, r: number): string {
  const k = r * 0.2;
  return `M${f(x)} ${f(y - r)}Q${f(x + k)} ${f(y - k)} ${f(x + r)} ${f(y)}`
    + `Q${f(x + k)} ${f(y + k)} ${f(x)} ${f(y + r)}`
    + `Q${f(x - k)} ${f(y + k)} ${f(x - r)} ${f(y)}`
    + `Q${f(x - k)} ${f(y - k)} ${f(x)} ${f(y - r)}Z`;
}

type Trace = { d: string; points: ToolbarPoint[] };

function createTrace(start: ToolbarPoint) {
  const trace: Trace = { d: `M${f(start.x)} ${f(start.y)}`, points: [start] };
  return {
    trace,
    curve(c1: ToolbarPoint, c2: ToolbarPoint, end: ToolbarPoint) {
      const begin = trace.points[trace.points.length - 1];
      trace.d += `C${f(c1.x)} ${f(c1.y)} ${f(c2.x)} ${f(c2.y)} ${f(end.x)} ${f(end.y)}`;
      for (let step = 1; step <= 24; step += 1) {
        const t = step / 24;
        const u = 1 - t;
        trace.points.push({
          x: u ** 3 * begin.x + 3 * u * u * t * c1.x + 3 * u * t * t * c2.x + t ** 3 * end.x,
          y: u ** 3 * begin.y + 3 * u * u * t * c1.y + 3 * u * t * t * c2.y + t ** 3 * end.y,
        });
      }
    },
    to(point: ToolbarPoint) {
      trace.d += `L${f(point.x)} ${f(point.y)}`;
      trace.points.push(point);
    },
  };
}

// 拧出来的毛线上斜着绕的浅纹：沿着线每隔 4.4px 一道，隔几道夹一道粉的（和球上那根粉线是一家）
function getYarnTwist(points: ToolbarPoint[]): { light: string; pink: string } {
  let light = '';
  let pink = '';
  let walked = 0;
  let next = 2;
  let order = 0;
  let total = 0;
  for (let index = 1; index < points.length; index += 1) {
    total += Math.hypot(points[index].x - points[index - 1].x, points[index].y - points[index - 1].y);
  }
  for (let index = 1; index < points.length; index += 1) {
    const begin = points[index - 1];
    const end = points[index];
    const length = Math.hypot(end.x - begin.x, end.y - begin.y);
    if (length === 0) continue;
    const angle = Math.atan2(end.y - begin.y, end.x - begin.x) - 0.95;
    const dx = Math.cos(angle) * 1.5;
    const dy = Math.sin(angle) * 1.5;
    while (next <= walked + length && next < total - 1) {
      const t = (next - walked) / length;
      const x = begin.x + (end.x - begin.x) * t;
      const y = begin.y + (end.y - begin.y) * t;
      const mark = `M${f(x - dx)} ${f(y - dy)}L${f(x + dx)} ${f(y + dy)}`;
      if (order % 7 === 3) pink += mark;
      else light += mark;
      order += 1;
      next += 4.4;
    }
    walked += length;
  }
  return { light, pink };
}

export type ToolbarYarnStrand = { d: string; light: string; pink: string };
export type ToolbarYarn = {
  // 整根线，从球那头开始：展开、收起时蒙版沿着它一笔画出来、收回去
  whole: string;
  main: ToolbarYarnStrand;
  // 从球里出来、越过聊天条下沿的那一小段，画在聊天条上面。有附件时没有：线从附件后面过去
  lead: ToolbarYarnStrand | null;
  knots: ToolbarPoint[];
  // 往上长时两头的小星钉
  pins: ToolbarPoint[];
  maskBox: ToolbarBox;
};

export function getToolbarYarn(layout: CompactToolbarLayout): ToolbarYarn {
  const { line, glassEdge: edge, width } = layout;
  const up = layout.direction === 'up';
  const yAt = (x: number) => getToolbarLineY(line, x);
  const strand = (trace: Trace): ToolbarYarnStrand => ({ d: trace.d, ...getYarnTwist(trace.points) });
  const begin = up ? line.from : line.from + HOOK;
  const end = up ? line.to : line.to - HOOK;
  const sweep = (path: ReturnType<typeof createTrace>) => {
    for (let step = 1; step <= 64; step += 1) {
      const x = begin + ((end - begin) * step) / 64;
      path.to({ x, y: yAt(x) });
    }
  };

  let main: ReturnType<typeof createTrace>;
  let lead: Trace | null = null;
  if (up) {
    // 线从球顶上出来，松松地绕到左边、搭在左边那颗星钉上，再横过去
    if (layout.insets.left > 0) {
      // 左边是她身边那列圆钮：不往外绕，从玻璃里面往右让一步再上去
      const begin0 = { x: BALL.x + 3, y: BALL.y - BALL.r + 11 };
      const exit = { x: line.from - 11, y: edge - 2 };
      const rise = exit.y - begin0.y;
      main = createTrace(begin0);
      if (edge < -COMPACT_SURFACE_ROW_HEIGHT && exit.x > THUMB_GUTTER) {
        // 玻璃上半截是附件的缩略图：先贴着它们左边的空当走，过了缩略图再往右拐
        const turn = { x: THUMB_GUTTER, y: edge + 26 };
        main.curve({ x: begin0.x + 1, y: begin0.y - 20 }, { x: turn.x, y: turn.y + 26 }, turn);
        main.curve({ x: turn.x, y: edge + 8 }, { x: exit.x - 1, y: edge + 10 }, exit);
      } else {
        main.curve({ x: begin0.x + 1, y: begin0.y + rise * 0.6 }, { x: exit.x - 1, y: exit.y - rise * 0.5 }, exit);
      }
      main.curve({ x: exit.x + 1, y: edge - 24 }, { x: line.from - 10, y: line.top + 18 }, { x: line.from, y: line.top });
    } else {
      main = createTrace({ x: BALL.x - 2, y: BALL.y - BALL.r + 11 });
      main.curve({ x: BALL.x - 3, y: edge - 10 }, { x: -5, y: edge - 8 }, { x: -5, y: edge - 44 });
      main.curve({ x: -5, y: line.top + 46 }, { x: line.from - 13, y: line.top + 13 }, { x: line.from, y: line.top });
    }
    sweep(main);
  } else {
    if (edge <= 0.5) {
      const leadPath = createTrace({ x: BALL.x + 3, y: BALL.y + BALL.r - 10 });
      leadPath.curve({ x: BALL.x + 4, y: BALL.y + BALL.r - 3 }, { x: line.from, y: edge - 8 }, { x: line.from, y: edge + 2 });
      lead = leadPath.trace;
    }
    main = createTrace({ x: line.from, y: edge - 6 });
    main.curve(
      { x: line.from + 1, y: edge + 4 },
      { x: begin - 7, y: yAt(begin) - 7 * getToolbarLineSlope(line, begin) },
      { x: begin, y: yAt(begin) },
    );
    sweep(main);
    main.curve(
      { x: end + 7, y: yAt(end) + 7 * getToolbarLineSlope(line, end) },
      { x: line.to - 1, y: edge + 4 },
      { x: line.to, y: edge - 6 },
    );
  }

  const knotColumns = layout.slots.filter(slot => slot.row === 0);
  const maskTop = Math.min(line.top, BALL.y) - 30;
  const maskBottom = Math.max(line.top + line.sag, BALL.y, edge) + 30;
  return {
    whole: lead ? lead.d + main.trace.d.slice(main.trace.d.indexOf('C')) : main.trace.d,
    main: strand(main.trace),
    lead: lead ? strand(lead) : null,
    knots: [...knotColumns, layout.plus].map(slot => ({ x: slot.x, y: slot.knotY })),
    pins: up ? [{ x: line.from, y: line.top }, { x: line.to, y: line.top }] : [],
    maskBox: { left: -30, top: maskTop, width: width + 60, height: maskBottom - maskTop },
  };
}

export type ToolbarChartStar = ToolbarPoint & { r: number; col: number };
export type ToolbarChartSegment = {
  d: string;
  // 出现的先后
  order: number;
  // 连着点亮的那颗：金线，底下另垫一道宽的光
  lit: boolean;
  dashed: boolean;
  // 一笔画过去的（星和星之间），还是直接显出来的
  drawn: boolean;
};
export type ToolbarChart = {
  segments: ToolbarChartSegment[];
  stars: ToolbarChartStar[];
  litStar: ToolbarChartStar | null;
  dust: ToolbarChartStar[];
  strays: ToolbarChartStar[];
};

// 每颗圆钮头顶一颗四芒星，大小不一、上下错开一点，细线连成折线，线不碰到星。
// litIndex：拿在手上的那一颗是第几个（-1 没有）
export function getToolbarChart(layout: CompactToolbarLayout, litIndex: number): ToolbarChart {
  const { line, plus, insets } = layout;
  const up = layout.direction === 'up';
  const right = layout.width - insets.right;
  const span = right - insets.left;
  const topRow = layout.slots.filter(slot => slot.row === 0);
  const bottomRow = layout.slots.filter(slot => slot.row === 1);
  const stars: ToolbarChartStar[] = topRow.map(slot => ({
    x: slot.x,
    y: slot.knotY + STAR_WANDER[slot.col % STAR_WANDER.length],
    r: STAR_SIZE[slot.col % STAR_SIZE.length],
    col: slot.col,
  }));
  const tailStar: ToolbarChartStar = { x: plus.x, y: plus.knotY + 1, r: TAIL_STAR_SIZE, col: plus.col };
  const litCol = topRow.find(slot => slot.index === litIndex)?.col ?? -1;
  const segments: ToolbarChartSegment[] = [];
  const add = (x1: number, y1: number, x2: number, y2: number, options: Omit<ToolbarChartSegment, 'd'>) => {
    if (Math.hypot(x2 - x1, y2 - y1) < 1.5) return;
    segments.push({ d: `M${f(x1)} ${f(y1)}L${f(x2)} ${f(y2)}`, ...options });
  };
  const gapOf = (star: ToolbarChartStar) => (star.col === litCol ? LIT_STAR_SIZE - 1 : star.r) + 3.5;
  const connect = (a: ToolbarPoint, gapA: number, b: ToolbarPoint, gapB: number, options: Omit<ToolbarChartSegment, 'd'>) => {
    const length = Math.hypot(b.x - a.x, b.y - a.y) || 1;
    const ux = (b.x - a.x) / length;
    const uy = (b.y - a.y) / length;
    add(a.x + ux * gapA, a.y + uy * gapA, b.x - ux * gapB, b.y - uy * gapB, options);
  };
  if (stars.length > 0) {
    if (!up) {
      connect({ x: BALL.x, y: layout.glassEdge - 2 }, 0, stars[0], gapOf(stars[0]), {
        order: 0, lit: litCol === 0, dashed: false, drawn: true,
      });
    }
    for (let index = 0; index < stars.length - 1; index += 1) {
      connect(stars[index], gapOf(stars[index]), stars[index + 1], gapOf(stars[index + 1]), {
        order: index + 1, lit: litCol === index || litCol === index + 1, dashed: false, drawn: true,
      });
    }
    const last = stars[stars.length - 1];
    connect(last, gapOf(last), tailStar, gapOf(tailStar), {
      order: stars.length, lit: litCol === last.col, dashed: true, drawn: false,
    });
  }
  // 星到圆钮的那一小段；点亮的那颗星放大了，占住这一段
  topRow.forEach((slot, index) => {
    if (slot.col === litCol) return;
    add(slot.x, stars[index].y + stars[index].r + 3, slot.x, slot.y - ORB_R - 2, {
      order: index, lit: false, dashed: false, drawn: false,
    });
  });
  add(plus.x, tailStar.y + tailStar.r + 3, plus.x, plus.y - PLUS_R - 2, {
    order: stars.length, lit: false, dashed: true, drawn: false,
  });
  // 上下两颗之间
  bottomRow.forEach((slot) => {
    const above = topRow[slot.col];
    add(slot.x, above.y + ORB_R + 2, slot.x, slot.y - ORB_R - 2, {
      order: slot.col, lit: slot.index === litIndex, dashed: false, drawn: false,
    });
  });
  // 星尘：线两边零零星星几粒
  const dust = [0.165, 0.31, 0.455, 0.6, 0.745, 0.875].map((ratio, index) => ({
    x: insets.left + span * ratio,
    y: getToolbarLineY(line, insets.left + span * ratio) + [-10, 13, -12, 11, -9, 14][index],
    r: index % 2 ? 0.9 : 1.2,
    col: index,
  }));
  const strays = (up
    ? [[insets.left + 92, line.top - 20, 3], [right - 120, line.top - 26, 3.8]]
    : [[76, layout.lowest + 16, 3], [right - 112, layout.lowest + 20, 3.8]]
  ).map(([x, y, r], index) => ({ x, y, r, col: index }))
    // 条很窄时两颗会挤到一起、跑到外面：放不下就不放
    .filter(star => star.x > insets.left + 8 && star.x < right - 8);
  return {
    segments,
    stars: [...stars.filter(star => star.col !== litCol), tailStar],
    litStar: litCol >= 0 ? { ...stars[litCol], r: LIT_STAR_SIZE } : null,
    dust,
    strays,
  };
}
