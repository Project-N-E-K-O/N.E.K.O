import { useState } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import compactChatStyles from '../../styles.css?inline';
import CompactToolHangers, { type CompactToolbarEntry } from './CompactToolHangers';
import { getCompactToolbarLayout, getCompactToolbarVisibleLimit } from './compactToolbarGeometry';
import { COMPACT_TOOLBAR_MAX_ITEMS, type CompactToolbarItemId } from './compactToolbarItems';

const ALL: CompactToolbarItemId[] = ['screenshot', 'import', 'jukebox', 'galgame', 'translate', 'export', 'lollipop', 'fist', 'hammer', 'rps'];
const LOCALS: CompactToolbarItemId[] = Array.from({ length: 5 }, (_unused, index) => (
  `local-12345678-1234-4123-8123-12345678900${index}` as const
));

const changes: CompactToolbarItemId[][] = [];
const activated: string[] = [];
const managed: boolean[] = [];

function Bar({
  initial,
  width = 430,
  editing: startEditing = false,
  editable = true,
  open = true,
  pool = ALL,
}: {
  initial: CompactToolbarItemId[];
  width?: number;
  editing?: boolean;
  editable?: boolean;
  open?: boolean;
  pool?: CompactToolbarItemId[];
}) {
  const [ids, setIds] = useState(initial);
  const [editing, setEditing] = useState(startEditing);
  const [held, setHeld] = useState<CompactToolbarItemId | null>(null);
  const entries = new Map<CompactToolbarItemId, CompactToolbarEntry>([...pool, ...initial].map(id => [id, {
    id,
    icon: 'props',
    label: id,
    ariaLabel: id,
    isProp: id === 'lollipop' || id === 'fist',
    pressed: held === id,
    onActivate: () => {
      activated.push(id);
      if (id === 'lollipop' || id === 'fist') setHeld(current => (current === id ? null : id));
    },
  }]));
  return (
    <CompactToolHangers
      open={open}
      layout={getCompactToolbarLayout({ width, count: Math.min(ids.length, getCompactToolbarVisibleLimit(width)), direction: 'down', glassEdge: 0 })}
      glassTop={-54}
      entries={entries}
      ids={ids}
      candidates={pool.filter(id => !ids.includes(id))}
      heldId={held}
      editing={editing}
      editable={editable}
      focusFirstOnOpen={() => false}
      onIdsChange={(next) => {
        changes.push(next);
        setIds(next);
      }}
      onEditingChange={setEditing}
      onManageProps={() => managed.push(true)}
    />
  );
}

const shown = () => Array.from(document.querySelectorAll('.compact-tool-hangers [data-compact-tool-id]'))
  .map(node => node.getAttribute('data-compact-tool-id'));
const orb = (id: string) => document.querySelector(`[data-compact-tool-id="${id}"]`) as HTMLButtonElement;
const hanger = (id: string) => orb(id).closest('.compact-tool-hanger') as HTMLElement;
// 圆钮中心在页面上的位置（jsdom 没有布局：外框当成在原点）
const centre = (id: string) => {
  const [x, y] = hanger(id).style.translate.split(' ').map(Number.parseFloat);
  return { x: x + 21, y: y + 21 };
};
const press = (id: string) => {
  const at = centre(id);
  vi.spyOn(hanger(id), 'getBoundingClientRect').mockReturnValue(new DOMRect(at.x - 21, at.y - 21, 42, 42));
  fireEvent.pointerDown(orb(id), { pointerId: 1, pointerType: 'mouse', button: 0, clientX: at.x, clientY: at.y });
  return at;
};
const moveTo = (point: { x: number; y: number }, pointerId = 1) => {
  fireEvent.pointerMove(window, { pointerId, clientX: point.x, clientY: point.y });
};
const drop = (type: 'pointerUp' | 'pointerCancel' = 'pointerUp') => {
  fireEvent[type](window, { pointerId: 1 });
};

beforeEach(() => {
  changes.length = 0;
  activated.length = 0;
  managed.length = 0;
  vi.stubGlobal('DOMRect', globalThis.DOMRect ?? class {
    x: number; y: number; width: number; height: number;
    constructor(x = 0, y = 0, width = 0, height = 0) { this.x = x; this.y = y; this.width = width; this.height = height; }
    get left() { return this.x; }
    get top() { return this.y; }
    get right() { return this.x + this.width; }
    get bottom() { return this.y + this.height; }
    toJSON() { return {}; }
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('lets closing and reopening interrupt a hover animation', () => {
  vi.useFakeTimers();
  render(<style>{compactChatStyles}</style>);
  const ids = ALL.slice(0, 2);
  const { container, rerender } = render(<Bar initial={ids} />);
  fireEvent.pointerEnter(hanger('screenshot'));
  const swing = hanger('screenshot').querySelector('.compact-tool-hanger-swing')!;
  const star = container.querySelector('.compact-tool-chart-star[data-nudged]')!;
  expect(getComputedStyle(swing).animation).toContain('--nk-hang-nudge');
  expect(getComputedStyle(star).animation).toContain('compact-tool-star-hover');

  rerender(<Bar initial={ids} open={false} />);
  expect(getComputedStyle(swing).animation).toContain('--nk-hang-out');
  expect(getComputedStyle(star).animation).not.toContain('compact-tool-star-hover');
  expect(container.querySelectorAll('[data-nudged]').length).toBe(0);

  rerender(<Bar initial={ids} />);
  expect(getComputedStyle(swing).animation).toContain('--nk-hang-in');
  expect(getComputedStyle(star).animation).toContain('compact-tool-star-in');
});

describe('arranging by dragging', () => {
  const six = ALL.slice(0, 6);

  it('moves a button to the slot it is dropped on, and saves once, on release', () => {
    render(<Bar initial={six} editing />);
    const target = centre('export');
    press('screenshot');
    moveTo(target);
    // 还拖着：别的先让开，但没有存
    expect(shown()).toEqual(['import', 'jukebox', 'galgame', 'translate', 'export', 'screenshot']);
    expect(changes).toEqual([]);
    drop();
    expect(changes).toEqual([['import', 'jukebox', 'galgame', 'translate', 'export', 'screenshot']]);
    // 松手时浏览器补发的那一下点击不能算「拿掉」
    fireEvent.click(orb('screenshot'));
    expect(shown()).toHaveLength(6);
  });

  it.each([
    ['dropped far outside', 'pointerUp' as const, { x: 200, y: 700 }],
    ['cancelled by the system', 'pointerCancel' as const, null],
  ])('puts the button back when %s', (_name, type, away) => {
    render(<Bar initial={six} editing />);
    const target = centre('export');
    press('screenshot');
    moveTo(target);
    if (away) moveTo(away);
    drop(type);
    expect(shown()).toEqual(six);
    expect(changes).toEqual([]);
  });

  it('does not start dragging on a tiny shake: that is still a click', () => {
    render(<Bar initial={six} editing />);
    const at = press('jukebox');
    moveTo({ x: at.x + 3, y: at.y + 2 });
    drop();
    fireEvent.click(orb('jukebox'), { detail: 1 });
    expect(shown()).toEqual(six.filter(id => id !== 'jukebox'));
  });

  it('does not drag unless arranging, and ignores a second finger', () => {
    const { unmount } = render(<Bar initial={six} />);
    const target = centre('export');
    press('screenshot');
    moveTo(target);
    drop();
    expect(shown()).toEqual(six);
    unmount();

    render(<Bar initial={six} editing />);
    press('screenshot');
    moveTo(target, 2);
    expect(shown()).toEqual(six);
    drop();
  });

  it('asks the desktop shell to keep the whole window under the mouse only while a drag is on', () => {
    const release = vi.fn();
    const acquire = vi.fn(() => release);
    vi.stubGlobal('__nekoAcquireForceInteractiveLease', acquire);
    render(<Bar initial={six} editing />);
    const at = press('screenshot');
    expect(acquire).not.toHaveBeenCalled();
    moveTo({ x: at.x + 40, y: at.y });
    moveTo({ x: at.x + 60, y: at.y });
    expect(acquire).toHaveBeenCalledTimes(1);
    expect(release).not.toHaveBeenCalled();
    drop();
    expect(release).toHaveBeenCalledTimes(1);
  });

  it('lets go when the buttons are folded mid-drag', () => {
    const release = vi.fn();
    vi.stubGlobal('__nekoAcquireForceInteractiveLease', () => release);
    const { rerender } = render(<Bar initial={six} editing />);
    const target = centre('export');
    press('screenshot');
    moveTo(target);
    rerender(<Bar initial={six} editing open={false} />);
    expect(release).toHaveBeenCalledTimes(1);
    expect(changes).toEqual([]);
  });
});

describe('taking off and putting up', () => {
  it('takes off one per double click: the second press lands on whatever slid in', () => {
    vi.useFakeTimers();
    render(<Bar initial={ALL.slice(0, 6)} editing />);
    fireEvent.click(orb('screenshot'), { detail: 1 });
    fireEvent.click(orb('import'), { detail: 2 });
    expect(shown()).toEqual(['import', 'jukebox', 'galgame', 'translate', 'export']);
    // 隔一会儿再点就是真的要再拿一颗
    act(() => { vi.advanceTimersByTime(400); });
    fireEvent.click(orb('import'), { detail: 1 });
    expect(shown()).toEqual(['jukebox', 'galgame', 'translate', 'export']);
    // 整理时点一颗是拿掉，不是用它
    expect(activated).toEqual([]);
  });

  it('keeps at least one and says so', () => {
    render(<Bar initial={['screenshot']} editing />);
    fireEvent.click(orb('screenshot'), { detail: 1 });
    expect(shown()).toEqual(['screenshot']);
    expect(changes).toEqual([]);
    expect(screen.getByRole('status')).toHaveTextContent('Keep at least one');
    fireEvent.keyDown(orb('screenshot'), { key: 'Delete' });
    expect(shown()).toEqual(['screenshot']);
  });

  it('stops at twelve and says so', () => {
    const twelve = [...ALL, ...LOCALS.slice(0, 2)];
    expect(twelve).toHaveLength(COMPACT_TOOLBAR_MAX_ITEMS);
    render(<Bar initial={twelve} pool={[...ALL, ...LOCALS]} editing />);
    fireEvent.click(document.querySelector(`[data-tray-id="${LOCALS[3]}"]`) as HTMLElement, { detail: 1 });
    expect(shown()).toEqual(twelve);
    expect(changes).toEqual([]);
    expect(screen.getByRole('status')).toHaveTextContent('12');
  });

  it('keeps what does not fit on a narrow bar in the tray, and can swap one back into view', () => {
    // 180 宽：一排两颗，两排四颗
    expect(getCompactToolbarVisibleLimit(180)).toBe(4);
    render(<Bar initial={ALL.slice(0, 6)} width={180} editing />);
    expect(shown()).toEqual(['screenshot', 'import', 'jukebox', 'galgame']);
    fireEvent.click(screen.getByRole('button', { name: 'Bring back export' }), { detail: 1 });
    expect(shown()).toEqual(['screenshot', 'import', 'jukebox', 'export']);
    // 一颗都没丢：让出来的那颗收进去了
    expect(changes[0]).toEqual(['screenshot', 'import', 'jukebox', 'export', 'galgame', 'translate']);
  });

  it('says how many are put away behind the plus', () => {
    render(<Bar initial={ALL.slice(0, 6)} width={180} />);
    expect(document.querySelector('.compact-tool-stowed-count')).toHaveTextContent('+2');
    // 数字本身不念，念的是整句
    expect(screen.getByRole('button', { name: 'Arrange, 2 more tucked in here' })).toBeInTheDocument();
  });

  it('always shows the one just put up, even when the rows are full: the last one makes way for it', () => {
    // 180 宽只露四颗，摆了五颗
    render(<Bar initial={ALL.slice(0, 5)} width={180} editing />);
    const cell = screen.getByRole('button', { name: 'Put up fist' });
    cell.focus();
    fireEvent.click(cell, { detail: 0 });
    expect(shown()).toEqual(['screenshot', 'import', 'jukebox', 'fist']);
    // 让出来的那颗收着，一颗都没丢
    expect(changes[0]).toEqual(['screenshot', 'import', 'jukebox', 'fist', 'galgame', 'translate']);
    // 键盘加的：焦点跟过去
    expect(document.activeElement).toBe(orb('fist'));
  });

  it('gives the focus back to the arrange button when the tray goes away, and takes nothing from the tray on its way out', () => {
    vi.useFakeTimers();
    const ids = ALL.slice(0, 6);
    const { rerender } = render(<Bar initial={ids} editing open />);
    const cell = screen.getByRole('button', { name: 'Put up fist' });
    const manage = screen.getByRole('button', { name: 'Manage, make props' });
    cell.focus();
    fireEvent.click(document.querySelector('.compact-tool-arrange')!);
    // 面板还在退场
    expect(document.querySelector('.compact-tool-tray')).toHaveClass('is-leaving');
    expect(document.activeElement).toBe(document.querySelector('.compact-tool-arrange'));
    fireEvent.click(cell, { detail: 0 });
    fireEvent.click(manage, { detail: 0 });
    expect(changes).toEqual([]);
    expect(managed).toEqual([]);
    rerender(<Bar initial={ids} editing open />);
    act(() => vi.advanceTimersByTime(400));
    expect(document.querySelector('.compact-tool-tray')).toBeNull();
  });

  it('asks the host to measure again after the last button of a rewrap has landed', () => {
    vi.useFakeTimers();
    const at: number[] = [];
    const note = () => at.push(Date.now());
    const { rerender } = render(<Bar initial={ALL} width={720} />);
    act(() => vi.advanceTimersByTime(3000));
    window.addEventListener('neko:compact-interaction-geometry-refresh', note);
    try {
      const start = Date.now();
      rerender(<Bar initial={ALL} width={347} />);
      const moved = ALL.filter(id => hanger(id).dataset.row === '1').length;
      expect(moved).toBe(4);
      act(() => vi.advanceTimersByTime(3000));
      // 最后一颗晚 (moved - 1) 拍出发、滑 560ms
      expect(Math.max(...at) - start).toBeGreaterThan((moved - 1) * 45 + 560);
      // 摆满时最多换 11 颗：也等得到
      expect(Math.max(...at) - start).toBeGreaterThan(10 * 45 + 560);
      const count = at.length;
      act(() => vi.advanceTimersByTime(5000));
      expect(at).toHaveLength(count);
    } finally {
      window.removeEventListener('neko:compact-interaction-geometry-refresh', note);
    }
  });

  it('cannot be arranged while a guide owns the bar', () => {
    render(<Bar initial={ALL.slice(0, 6)} editable={false} />);
    expect(screen.getByRole('button', { name: /Arrange/ })).toBeDisabled();
  });
});

describe('when the bar is dragged narrower or wider', () => {
  type Call = {
    node: HTMLElement;
    keyframes: Array<Record<string, string | number>>;
    animation: { cancel: () => void; onfinish: (() => void) | null; oncancel: (() => void) | null };
  };
  const proto = HTMLElement.prototype as unknown as { animate?: unknown };
  // jsdom 没有 element.animate：装一个只记账的
  const stubAnimate = () => {
    const calls: Call[] = [];
    proto.animate = function animate(this: HTMLElement, keyframes: Call['keyframes']) {
      const animation = { cancel: vi.fn(), onfinish: null, oncancel: null };
      calls.push({ node: this, keyframes, animation });
      return animation;
    };
    return calls;
  };
  afterEach(() => {
    delete proto.animate;
  });
  const six = ALL.slice(0, 6);

  it('drops the last of the row to the next row, and takes it back up when there is room again', () => {
    const { rerender } = render(<Bar initial={six} width={430} />);
    expect(six.map(id => hanger(id).dataset.row)).toEqual(['0', '0', '0', '0', '0', '0']);
    const wide = centre('import').x - centre('screenshot').x;
    // 窄一点：先挤
    rerender(<Bar initial={six} width={360} />);
    expect(six.map(id => hanger(id).dataset.row)).toEqual(['0', '0', '0', '0', '0', '0']);
    expect(centre('import').x - centre('screenshot').x).toBeLessThan(wide);
    // 再窄：最后一颗到下一排，挂在第一颗下面
    rerender(<Bar initial={six} width={340} />);
    expect(six.map(id => hanger(id).dataset.row)).toEqual(['0', '0', '0', '0', '0', '1']);
    expect(centre('export').x).toBe(centre('screenshot').x);
    expect(shown()).toEqual(six);
    rerender(<Bar initial={six} width={430} />);
    expect(six.map(id => hanger(id).dataset.row)).toEqual(['0', '0', '0', '0', '0', '0']);
  });

  it('follows the edge without sliding, and only slides once the rows change', () => {
    const calls = stubAnimate();
    const { rerender } = render(<Bar initial={six} width={430} />);
    rerender(<Bar initial={six} width={400} />);
    rerender(<Bar initial={six} width={380} />);
    expect(calls).toHaveLength(0);
    rerender(<Bar initial={six} width={340} />);
    // 换排的那一颗：解下来，绕一道弯过去
    const moved = calls.find(call => call.node === hanger('export'))!;
    expect(moved.keyframes.length).toBeGreaterThan(2);
    expect(hanger('export')).toHaveAttribute('data-flying');
    // 留在这一排的：直着滑
    const stayed = calls.find(call => call.node === hanger('screenshot'))!;
    expect(stayed.keyframes).toHaveLength(2);
    expect(hanger('screenshot')).not.toHaveAttribute('data-flying');
    // 到了：重新挂上，晃一下
    act(() => moved.animation.onfinish?.());
    expect(hanger('export')).not.toHaveAttribute('data-flying');
    expect(hanger('export')).toHaveAttribute('data-nudged');
    // 它挂在第一颗下面，这一串一起晃；别的列不动
    expect(hanger('screenshot')).toHaveAttribute('data-nudged');
    expect(hanger('import')).not.toHaveAttribute('data-nudged');
  });

  it('does not let a slide that was overtaken clear the marks of the one that replaced it', () => {
    const calls = stubAnimate();
    const { rerender } = render(<Bar initial={six} width={430} />);
    rerender(<Bar initial={six} width={340} />);
    const first = calls.find(call => call.node === hanger('export'))!;
    // 还没到，条又拉宽了：往回走
    rerender(<Bar initial={six} width={430} />);
    const second = calls.filter(call => call.node === hanger('export'))[1];
    expect(first.animation.cancel).toHaveBeenCalled();
    act(() => first.animation.oncancel?.());
    expect(hanger('export')).toHaveAttribute('data-flying');
    act(() => second.animation.onfinish?.());
    expect(hanger('export')).not.toHaveAttribute('data-flying');
  });

  it('ignores a landing that finishes while the toolbar is opening', () => {
    const calls = stubAnimate();
    const { container, rerender } = render(<Bar initial={six} width={430} open={false} />);
    rerender(<Bar initial={six} width={430} />);
    rerender(<Bar initial={six} width={340} />);
    const moved = calls.find(call => call.node === hanger('export'))!;
    act(() => moved.animation.onfinish?.());
    expect(hanger('export')).not.toHaveAttribute('data-flying');
    expect(container.querySelectorAll('[data-nudged]').length).toBe(0);
  });

  it('tucks what no longer fits into the plus and lets it out again', () => {
    const calls = stubAnimate();
    const { rerender } = render(<Bar initial={six} width={340} />);
    rerender(<Bar initial={six} width={180} />);
    expect(shown()).toEqual(six.slice(0, 4));
    // 收进去的两颗各有一张替身飞向小加号
    const ghosts = Array.from(document.querySelectorAll<HTMLElement>('.compact-tool-ghosts > .compact-tool-ghost'));
    expect(ghosts).toHaveLength(2);
    ghosts.forEach((ghost) => {
      expect(ghost).toHaveAttribute('aria-hidden', 'true');
      expect(ghost).not.toHaveAttribute('data-compact-hit-region');
    });
    expect(document.querySelector('.compact-tool-stowed-count')).toHaveTextContent('+2');
    act(() => calls.filter(call => ghosts.includes(call.node)).forEach(call => call.animation.onfinish?.()));
    expect(document.querySelectorAll('.compact-tool-ghosts > *')).toHaveLength(0);
    // 拉宽：从小加号里出来
    calls.length = 0;
    rerender(<Bar initial={six} width={340} />);
    expect(shown()).toEqual(six);
    const back = calls.filter(call => call.node === hanger('export'));
    expect(back.some(call => 'scale' in call.keyframes[0])).toBe(true);
    expect(back.some(call => 'translate' in call.keyframes[0])).toBe(true);
    expect(document.querySelector('.compact-tool-stowed-count')).toHaveTextContent('');
  });

  it('just puts everything in place when motion is turned down', () => {
    const calls = stubAnimate();
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query.includes('reduce'), addEventListener() {}, removeEventListener() {} }));
    const { rerender } = render(<Bar initial={six} width={430} />);
    rerender(<Bar initial={six} width={340} />);
    rerender(<Bar initial={six} width={180} />);
    expect(calls).toHaveLength(0);
    expect(document.querySelectorAll('.compact-tool-ghosts > *')).toHaveLength(0);
    expect(shown()).toEqual(six.slice(0, 4));
  });
});

describe('popover mutual exclusion with tag and active orb state', () => {
  it('marks the anchor orb active/expanded and hides the hover tag while a popover is open', () => {
    const ids: CompactToolbarItemId[] = ['screenshot', 'play', 'watch'];
    const entries = new Map<CompactToolbarItemId, CompactToolbarEntry>(ids.map(id => [id, {
      id,
      icon: 'props',
      label: id,
      ariaLabel: id,
      isProp: false,
      hasPopup: id === 'play' || id === 'watch',
      onActivate: () => {},
    }]));
    const layout = getCompactToolbarLayout({ width: 430, count: ids.length, direction: 'down', glassEdge: 0 });
    const closed = () => {};
    const { rerender, container } = render(
      <CompactToolHangers
        open
        layout={layout}
        glassTop={-54}
        entries={entries}
        ids={ids}
        candidates={[]}
        heldId={null}
        editing={false}
        editable
        focusFirstOnOpen={() => false}
        onIdsChange={() => {}}
        onEditingChange={() => {}}
        onManageProps={() => {}}
        popover={null}
        onPopoverClose={closed}
      />,
    );
    fireEvent.pointerEnter(hanger('play'));
    expect(container.querySelector('.compact-tool-tag')).toHaveTextContent('play');
    expect(orb('play')).toHaveAttribute('aria-haspopup', 'dialog');
    expect(orb('play')).toHaveAttribute('aria-expanded', 'false');

    rerender(
      <CompactToolHangers
        open
        layout={layout}
        glassTop={-54}
        entries={entries}
        ids={ids}
        candidates={[]}
        heldId={null}
        editing={false}
        editable
        focusFirstOnOpen={() => false}
        onIdsChange={() => {}}
        onEditingChange={() => {}}
        onManageProps={() => {}}
        popover={{ id: 'play', title: 'Play together', ariaLabel: 'Play together', content: <button type="button">Soccer</button> }}
        onPopoverClose={closed}
      />,
    );
    expect(container.querySelector('.compact-tool-tag')).toBeNull();
    expect(orb('play')).toHaveClass('is-active');
    expect(orb('play')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('dialog', { name: 'Play together' })).toBeInTheDocument();
  });
});
