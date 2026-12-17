import { describe, expect, it } from 'vitest';
import {
  findNearestToolbarSlot,
  getCompactToolbarCapacity,
  getCompactToolbarDepth,
  getCompactToolbarLayout,
  getCompactToolbarVisibleLimit,
  getToolbarChart,
  getToolbarInsets,
  getToolbarLineY,
  getToolbarRehangPath,
  getToolbarStagger,
  getToolbarSwing,
  getToolbarYarn,
  TOOLBAR_HANG_LENGTH,
  TOOLBAR_ORB_SIZE,
  TOOLBAR_PLUS_SIZE,
} from './compactToolbarGeometry';

// 最窄能拖到 180（再窄的是手机上贴边时），最宽 720。每 8px 量一次，折成几列的分界都会踩到
const WIDTHS = [...Array.from({ length: 71 }, (_unused, index) => 160 + index * 8), 900];
const layoutOf = (width: number, count: number, direction: 'up' | 'down' = 'down', glassEdge = direction === 'up' ? -54 : 0) => (
  getCompactToolbarLayout({ width, count, direction, glassEdge })
);

describe('where the hanging buttons go', () => {
  it('fits as many in a row as the bar is wide: seven at the default width, all twelve on the widest', () => {
    expect(getCompactToolbarCapacity(430)).toBe(7);
    expect(getCompactToolbarCapacity(720)).toBe(12);
    expect(getCompactToolbarCapacity(2000)).toBe(12);
    expect(getCompactToolbarCapacity(180)).toBe(2);
    expect(getCompactToolbarCapacity(60)).toBe(1);
    expect(getCompactToolbarVisibleLimit(180)).toBe(4);
    // 条越宽，一排只会放得更多
    WIDTHS.slice(1).forEach((width, index) => {
      expect(getCompactToolbarCapacity(width), String(width)).toBeGreaterThanOrEqual(getCompactToolbarCapacity(WIDTHS[index]));
    });
  });

  it('closes the buttons up as the bar narrows, then lets the last one of the row drop to the next row', () => {
    // 宽裕时两颗之间空 12，不再往外撑
    expect(layoutOf(430, 6).pitch).toBe(54);
    expect(layoutOf(720, 6).pitch).toBe(54);
    // 窄了先挤
    const squeezed = layoutOf(360, 6);
    expect(squeezed.cols).toBe(6);
    expect(squeezed.pitch).toBeLessThan(54);
    expect(squeezed.pitch).toBeGreaterThanOrEqual(48);
    // 最挤时两颗之间空 6：347 宽刚好还是一排，再窄 1px 就换排
    expect(layoutOf(347, 6)).toMatchObject({ cols: 6, pitch: 48 });
    expect(layoutOf(346, 6).cols).toBe(5);
    // 挤到头，最后一颗换到下一排，上面那一排又松开
    const wrapped = layoutOf(340, 6);
    expect(wrapped.cols).toBe(5);
    expect(wrapped.twoRows).toBe(true);
    expect(wrapped.slots[5]).toMatchObject({ row: 1, col: 0 });
    expect(wrapped.pitch).toBeGreaterThan(squeezed.pitch);
    // 拉宽了再回到一排
    expect(layoutOf(720, 12).twoRows).toBe(false);
    for (const width of WIDTHS) {
      const { pitch, cols } = layoutOf(width, 12);
      if (cols > 1) {
        expect(pitch, String(width)).toBeGreaterThanOrEqual(48);
        expect(pitch, String(width)).toBeLessThanOrEqual(54);
      }
    }
  });

  it('keeps everything inside the bar, apart from each other, in at most two rows', () => {
    for (const width of WIDTHS) {
      for (let count = 0; count <= 12; count += 1) {
        for (const direction of ['down', 'up'] as const) {
          const layout = layoutOf(width, count, direction);
          const name = `${width}/${count}/${direction}`;
          expect(layout.count, name).toBe(Math.min(count, getCompactToolbarVisibleLimit(width)));
          expect(new Set(layout.slots.map(slot => slot.row)).size, name).toBeLessThanOrEqual(2);
          const circles = [
            ...layout.slots.map(slot => ({ x: slot.x, y: slot.y, r: TOOLBAR_ORB_SIZE / 2 })),
            { x: layout.plus.x, y: layout.plus.y, r: TOOLBAR_PLUS_SIZE / 2 },
          ];
          circles.forEach((circle, index) => {
            expect(circle.x - circle.r, name).toBeGreaterThanOrEqual(0);
            expect(circle.x + circle.r, name).toBeLessThanOrEqual(width);
            // 不压聊天条
            if (direction === 'down') expect(circle.y - circle.r, name).toBeGreaterThanOrEqual(layout.glassEdge + 8);
            else expect(circle.y + circle.r, name).toBeLessThanOrEqual(layout.glassEdge - 8);
            circles.slice(index + 1).forEach((other) => {
              const gap = Math.hypot(circle.x - other.x, circle.y - other.y) - circle.r - other.r;
              expect(gap, name).toBeGreaterThanOrEqual(6);
            });
          });
        }
      }
    }
  });

  it('hangs the second row right under the first', () => {
    const { slots, cols } = layoutOf(430, 9);
    expect(cols).toBe(7);
    expect(slots.slice(7).map(slot => slot.x)).toEqual(slots.slice(0, 2).map(slot => slot.x));
    expect(slots[7].y).toBeGreaterThan(slots[0].y + TOOLBAR_ORB_SIZE);
  });

  it('ties every button to the line by a string of the same length', () => {
    const { slots, line } = layoutOf(430, 6);
    slots.forEach((slot) => {
      expect(slot.knotY).toBeCloseTo(getToolbarLineY(line, slot.x), 5);
      expect(slot.y - TOOLBAR_ORB_SIZE / 2 - slot.knotY).toBeCloseTo(TOOLBAR_HANG_LENGTH, 5);
    });
  });

  it('reports a box that holds every button, the line and the name tag', () => {
    for (const direction of ['down', 'up'] as const) {
      const { slots, plus, box, line } = layoutOf(430, 12, direction);
      const bottom = box.top + box.height;
      [...slots, plus].forEach((slot) => {
        expect(slot.y - TOOLBAR_ORB_SIZE / 2).toBeGreaterThanOrEqual(box.top);
        expect(slot.y + TOOLBAR_ORB_SIZE / 2).toBeLessThanOrEqual(bottom);
      });
      expect(line.top).toBeGreaterThanOrEqual(box.top);
    }
    expect(getCompactToolbarDepth(layoutOf(430, 12))).toBeGreaterThan(getCompactToolbarDepth(layoutOf(430, 6)));
  });

  it('never reports past the edge of the screen: the desktop shell would push the whole window back up', () => {
    const roomy = layoutOf(430, 6);
    // 刚好放得下圆钮、放不下名字牌：照样往下挂，上报的框截到屏幕底边
    const room = getCompactToolbarDepth(roomy);
    const tight = getCompactToolbarLayout({ width: 430, count: 6, direction: 'down', glassEdge: 0, roomBelow: room });
    expect(tight.box.top + tight.box.height).toBe(room);
    expect(roomy.box.top + roomy.box.height).toBeGreaterThan(room);
    expect(tight.slots).toEqual(roomy.slots);
    // 圆钮本身总在框里
    tight.slots.forEach(slot => expect(slot.y + TOOLBAR_ORB_SIZE / 2).toBeLessThanOrEqual(room));
  });

  it('starts beside the column of buttons next to her instead of on top of it', () => {
    const bar = { left: 945, right: 1375 };
    const column = [{ left: 933, right: 981 }, { left: 941, right: 973 }];
    const insets = getToolbarInsets(bar, column);
    expect(insets.right).toBe(0);
    for (const count of [1, 6, 7, 12]) {
      const layout = getCompactToolbarLayout({ width: 430, count, direction: 'up', glassEdge: -54, insets });
      expect(layout.count).toBe(count);
      layout.slots.forEach(slot => expect(bar.left + slot.x - TOOLBAR_ORB_SIZE / 2).toBeGreaterThanOrEqual(981 + 8));
      expect(layout.plus.x + TOOLBAR_PLUS_SIZE / 2).toBeLessThanOrEqual(430);
      // 线也不从那一列上面绕过去
      const points = getToolbarYarn(layout).main.d.match(/-?[\d.]+ -?[\d.]+/g)!.map(pair => pair.split(' ').map(Number));
      points.filter(([, y]) => y < -54).forEach(([x]) => expect(bar.left + x).toBeGreaterThan(981 + 5));
      // 也不贴着最左边那两颗
      const left = Math.min(...layout.slots.map(slot => slot.x)) - TOOLBAR_ORB_SIZE / 2;
      points.filter(([x, y]) => x < layout.slots[0].x && y < -60 && y > layout.slots[0].y - TOOLBAR_ORB_SIZE / 2)
        .forEach(([x]) => expect(left - x).toBeGreaterThanOrEqual(6));
    }
    // 往下挂碰不到那一列：不让
    expect(getCompactToolbarLayout({ width: 430, count: 6, direction: 'down', glassEdge: 0, insets }).slots)
      .toEqual(layoutOf(430, 6).slots);
  });

  it.each([
    ['the column on the right', [{ left: 1340, right: 1388 }], { left: 0, right: 45 }],
    ['a column that does not touch the bar', [{ left: 870, right: 918 }], { left: 0, right: 0 }],
    ['a column right in the middle: nowhere to go', [{ left: 1130, right: 1178 }], { left: 0, right: 0 }],
    ['nothing there', [], { left: 0, right: 0 }],
  ])('handles %s', (_name, obstacles, insets) => {
    expect(getToolbarInsets({ left: 945, right: 1375 }, obstacles)).toEqual(insets);
  });

  it('takes the one that changes rows around the others instead of straight through them', () => {
    // 从上排最右边下到下排最左边：出发点在落点的右上方
    const down = getToolbarRehangPath(270, -54);
    expect(down[0]).toEqual({ x: 270, y: -54 });
    expect(down[down.length - 1]).toEqual({ x: 0, y: 0 });
    // 先直着下来，再贴着下排横过去
    expect(Math.abs(down[1].x - down[0].x)).toBeLessThan(Math.abs(down[1].y - down[0].y) * 0.4);
    expect(down[Math.floor(down.length / 2)].y).toBeGreaterThan(-54 / 2);
    // 从下排上到上排：先横过去，最后直着上去
    const up = getToolbarRehangPath(-270, 54);
    const last = up.length - 1;
    expect(Math.abs(up[1].y - up[0].y)).toBeLessThan(Math.abs(up[1].x - up[0].x) * 0.4);
    expect(Math.abs(up[last].x - up[last - 1].x)).toBeLessThan(Math.abs(up[last].y - up[last - 1].y) * 0.4);
    // 一路都不跑到下排下面太远的地方（名字牌的那点地方之内），也不绕到两头外面去
    [...down, ...up.map(point => ({ x: point.x, y: point.y - 54 }))].forEach((point) => {
      expect(point.y).toBeLessThanOrEqual(12);
      expect(Math.abs(point.x)).toBeLessThanOrEqual(270);
    });
  });

  it('keeps the old arrangement on the bar while it fades, even though the bar has moved on', () => {
    // 一排六颗的旧画，条已经窄到只放得下五颗：照旧六列，两头跟着现在的条
    const now = layoutOf(340, 6);
    const old = getCompactToolbarLayout({ ...now.input, count: 6, cols: 6 });
    expect(old.cols).toBe(6);
    expect(old.twoRows).toBe(false);
    expect(old.line.to).toBe(now.line.to);
    expect(old.capacity).toBe(now.capacity);
    expect(JSON.stringify(getToolbarYarn(old))).not.toMatch(/NaN|Infinity/);
  });

  it('does not make a long row wait longer to drop in, and swings less when the buttons sit close', () => {
    expect([0, 3, 5].map(col => getToolbarStagger(col, 6))).toEqual([0, 3, 5]);
    expect(getToolbarStagger(0, 12)).toBe(0);
    expect(getToolbarStagger(11, 12)).toBe(5);
    expect(getToolbarStagger(12, 12)).toBeGreaterThan(5);
    expect(getToolbarSwing(layoutOf(430, 6))).toBe(1);
    expect(getToolbarSwing(layoutOf(430, 1))).toBe(1);
    const tight = layoutOf(348, 6);
    expect(tight.cols).toBe(6);
    expect(getToolbarSwing(tight)).toBeLessThan(0.6);
    expect(getToolbarSwing(tight)).toBeGreaterThanOrEqual(0.5);
  });

  it('finds the slot under the hand, and none once the hand is far away', () => {
    const layout = layoutOf(430, 6);
    expect(findNearestToolbarSlot(layout, { x: layout.slots[3].x + 10, y: layout.slots[3].y - 6 })).toBe(3);
    expect(findNearestToolbarSlot(layout, { x: layout.slots[3].x, y: layout.slots[3].y + 200 })).toBe(-1);
  });
});

describe('what the buttons hang from', () => {
  it('draws the yarn out of the ball, over the bar only when nothing grows below it', () => {
    expect(getToolbarYarn(layoutOf(430, 6)).lead).not.toBeNull();
    // 有附件时线从附件后面过去，不压在图上
    expect(getToolbarYarn(layoutOf(430, 6, 'down', 70)).lead).toBeNull();
    const yarn = getToolbarYarn(layoutOf(430, 6));
    // 每颗圆钮一个结，小加号也有一个
    expect(yarn.knots).toHaveLength(7);
    expect(yarn.whole.startsWith('M')).toBe(true);
    expect(yarn.pins).toHaveLength(0);
    expect(getToolbarYarn(layoutOf(430, 6, 'up')).pins).toHaveLength(2);
  });

  it('keeps off the thumbnails when the attachments are in the bar and the line has to step aside', () => {
    const edge = -54 - 70;
    const layout = getCompactToolbarLayout({ width: 430, count: 12, direction: 'up', glassEdge: edge, insets: { left: 67, right: 0 } });
    const points = [...getToolbarYarn(layout).main.d.matchAll(/C[^CL]+? (-?[\d.]+) (-?[\d.]+)(?=[CL]|$)/g)].map(m => [Number(m[1]), Number(m[2])]);
    expect(points.length).toBeGreaterThan(2);
    // 缩略图从 x 65、玻璃顶边下面 17 开始
    points.filter(([, y]) => y > edge + 17).forEach(([x]) => expect(x).toBeLessThanOrEqual(58));
  });

  it('never writes a broken number into a path', () => {
    for (const width of WIDTHS) {
      for (const count of [0, 1, 2, 6, 7, 12]) {
        for (const direction of ['down', 'up'] as const) {
          const layout = getCompactToolbarLayout({
            width, count, direction, glassEdge: direction === 'up' ? -124 : 0, insets: { left: count * 5, right: 0 },
          });
          const text = JSON.stringify([getToolbarYarn(layout), getToolbarChart(layout, count - 1)]);
          expect(text, `${width}/${count}/${direction}`).not.toMatch(/NaN|Infinity|null,null/);
        }
      }
    }
  });
});
