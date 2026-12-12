// 聊天条和毛线球之间的收起 / 展开（定稿「拉线头」，DESIGN-R3-BALL 第一节第二种）。
//
// 球只有一颗：条里那颗、收起后的小球是同一颗在不同处境下的样子。小球垂着的线头末端有个小圈，这个小圈
// 就是条右边那颗圆钮。展开：小圈带着线从球那里被拉出去，沿条的中线拉到右端（线先有一点松弛的弧，到位时绷直），
// 然后这根线上下鼓开成玻璃，小圈长大成圆钮、里面显出加号，字和把手淡进来，球连续变回条里的大小。收起是它倒过来。
//
// 整段只由一个进度数 m 决定（0 = 条，1 = 小球），画面上每样东西都是 m 的函数，所以中途再点就是 m 掉头往回走。
// 每帧直接写 DOM（不经 React 渲染）：玻璃的形状靠 clip-path 裁它的几层底（::before、::after、折光图），
// 描边画在一层 SVG 上，线、圈、球的转动和大小都是 transform —— 都不引起重排。
// 开始收（或从小球放线）时量一次外框，之后每帧照这份快照画；快照在的时候外框的盒子钉在量到的样子（见 ensureSnapshot），
// 条这时候该变高变矮（她的全文收回、抽屉收起）也不跟着变，不然线和玻璃跟不上球。收到头、或者收到一半掉头时，
// 玻璃已经收进一行以内，这时把快照和钉子换到条眼下的样子（见 resnap）；放回到头才把钉子拔掉。
// 线头的形状和网页上收起后的小球、桌面壳读的序列帧是同一条曲线：static/app/app-react-chat-window/yarn-ball.js（window.NekoYarnBall）。

type Point = [number, number];

type YarnSpec = {
  unit: number;
  visibleRatio: number;
  pose: { hang: { angle: number; curl: number }; straight: { angle: number; curl: number } };
  stroke: { edge: number; fill: number; core: number };
  color: { edge: string; fill: string; core: string; coreOpacity: number };
  desktop: { frame: number; bodyCenter: Point; bodyVisible: number };
  web: { box: number; bodyCenter: Point; bodyVisible: number; barVisible: number };
};

type YarnApi = {
  SPEC: YarnSpec;
  R_LOOP: number;
  I_LOOP: number;
  I_END: number;
  I_LAST: number;
  buildTail: (len: number, angDeg: number, curl: number) => Point[];
  smoothPath: (pts: Point[], from?: number, to?: number) => string;
};

function yarnApi(): YarnApi | null {
  if (typeof window === 'undefined') return null;
  const api = (window as unknown as { NekoYarnBall?: YarnApi }).NekoYarnBall;
  return api && typeof api.buildTail === 'function' ? api : null;
}

export type CompactYarnFoldElements = {
  shell: HTMLElement;
  frame: HTMLElement;
  ball: HTMLElement;
  icon: HTMLElement;
  /** 线和圈、玻璃描边（在球下面） */
  under: SVGSVGElement;
  /** 球自己垂着的线头（在球身上面） */
  tail: SVGSVGElement;
  orb: HTMLElement | null;
};

export type CompactYarnFoldPhase = 'idle' | 'collapsing' | 'unfolding' | 'handoff';

export type CompactYarnFoldOptions = {
  getElements: () => CompactYarnFoldElements | null;
  /** 桌面端：收起后的小球是壳的另一个窗口，从「只剩球、线头收着」的样子接上它的出现动画 */
  desktop: () => boolean;
  /** m 到 1：请宿主把聊天窗换成小球。返回 false 表示宿主没接（这时条留在小球的样子，点它照样展开） */
  onFolded: () => boolean | void;
  /** 字、把手、小麦克风这些该藏起来（true）还是该淡回来（false） */
  onContentHidden: (hidden: boolean) => void;
  /** 展开的第一帧已经画好（宿主据此拿掉钉在原地的那颗小球） */
  onUnfoldPainted?: () => void;
  /** 收放阶段变化：供桌面壳在收起时提前预热外置球、动画期间冻结窗口重排 */
  onRollingChange?: (phase: CompactYarnFoldPhase) => void;
};

const H = 54;               // 条一行的高度
const BALL_C = 27;          // 球心在锚线上方多高（= 一行的一半）
const DBL_MS = 320;         // 这么短的两下当成一次（双击只算一下）
const OPEN_U = 0.12;        // 展开时 u 退到这里，字和把手淡回来
const SVG_NS = 'http://www.w3.org/2000/svg';

const clamp01 = (v: number) => Math.max(0, Math.min(1, v));
const seg = (v: number, a: number, b: number) => clamp01((v - a) / (b - a));
const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
const smooth = (t: number) => t * t * (3 - 2 * t);

type Spring = { x: number; v: number; t: number; k: number; c: number };
const spring = (k: number, c: number, x = 0): Spring => ({ x, v: 0, t: x, k, c });
function stepSpring(s: Spring, dt: number) {
  const n = Math.max(1, Math.ceil(dt / (1 / 240)));
  const h = dt / n;
  for (let i = 0; i < n; i += 1) {
    const a = -s.k * (s.x - s.t) - s.c * s.v;
    s.v += a * h;
    s.x += s.v * h;
  }
}
const snapSpring = (s: Spring) => { s.x = s.t; s.v = 0; };
const atRest = (s: Spring) => Math.abs(s.x - s.t) < 0.002 && Math.abs(s.v) < 0.01;

function cssMs(el: Element, name: string, fallback: number) {
  const raw = getComputedStyle(el).getPropertyValue(name).trim();
  if (!raw) return fallback;
  const n = parseFloat(raw);
  if (!Number.isFinite(n)) return fallback;
  return raw.endsWith('ms') ? n : raw.endsWith('s') ? n * 1000 : n;
}
function cssNum(el: Element, name: string, fallback: number) {
  const n = parseFloat(getComputedStyle(el).getPropertyValue(name));
  return Number.isFinite(n) ? n : fallback;
}
function desktopBallFrameScale(el: Element) {
  const raw = cssNum(el, '--desktop-compact-ball-scale', 1);
  return Math.max(0.5, Math.min(2, raw));
}
function reducedMotion() {
  try {
    return !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  } catch (_) {
    return false;
  }
}

type Snapshot = {
  T: number;          // 一行的条收成小球要多久（ms）
  a: number;          // 多行先收成一行那一段占 m 的多少
  tall: boolean;
  openM: number;
  W: number;          // 玻璃外框宽
  frameH: number;
  rowC: number;       // 一行的中线在外框里的 y
  radius: number;     // 外框原来的圆角
  stroke: number;
  bx: number;         // 球心 x（从外框左沿量）
  orbX: number;       // 圆钮圆心 x
  orbR: number;
  night: boolean;
  desktop: boolean;
  // 坐标换算：fold 坐标（原点 = 外框左沿、锚线；y 往上是负的）到两层 SVG 自己的坐标
  under: Point;
  tail: Point;
  barBox: number;     // 条里球身那张图的边长
  endBox: number;     // 小球的球身边长
  endOff: Point;      // 小球球心相对条里球心的位置
  endLen: number;     // 小球垂着的线头长度（网页 1；桌面端 0，壳的出现动画把它甩出来）
};

// 网页端收起交接超时兜底（高于桌面桥接 2600ms 取消 + 500ms 硬超时之和，确保正常桌面结算优先，
// 仅在宿主失联或未回 pending:false / reset 时自动 reset 让输入条恢复可交互、解除几何冻结）。
const COLLAPSE_HANDOFF_FALLBACK_MS = 3600;

export class CompactYarnFold {
  m = 0;
  dir = 0;
  private opts: CompactYarnFoldOptions;
  private snap: Snapshot | null = null;
  private raf = 0;
  private last = 0;
  private lastToggle = -1e9;
  private contentHidden = false;
  private unfoldPaintPending = false;
  private unfoldHeld = false;
  private unfoldFrom: Point | null = null;
  private collapseHandoffPending = false;
  private collapseHandoffTimer = 0;
  private phase: CompactYarnFoldPhase = 'idle';
  private travel: Point = [0, 0];   // 小球被拖开以后再展开：球先从那里滚回条里
  // 球滚回条里这一段：从 from 出发，m 从 m0 走到 m1 时滚到条里那颗的位置（travel 归零）
  private travelSeg: { from: Point; m0: number; m1: number } | null = null;
  private sq = spring(520, 15);
  private lean = spring(240, 8);
  private ang = spring(150, 8, -4);
  private curl = spring(130, 10, 0);
  private hoverT = -1;
  private pressed = false;
  private dragV: Point = [0, 0];
  private lastBall: { x: number; t: number } | null = null;
  private built = false;
  private disposed = false;

  constructor(opts: CompactYarnFoldOptions) {
    this.opts = opts;
  }

  get busy() {
    return this.dir !== 0 || this.m > 0 || this.unfoldHeld || this.collapseHandoffPending;
  }

  /** 点条里的球：停着就换到另一头，正在收就掉头展开，正在展开就掉头收。
   *  onFoldStart：从条停着的样子真要开始收时才调（收工具、收历史区这类准备）；被当成双击第二下丢掉的那一下不调。
   *  返回这一下算不算数。 */
  toggle(onFoldStart?: () => void) {
    if (this.collapseHandoffPending || this.unfoldHeld) return false;
    const now = performance.now();
    if (now - this.lastToggle < DBL_MS) return false;
    this.lastToggle = now;
    if (this.dir) this.run(this.dir > 0 ? 0 : 1);
    else if (this.m >= 1) this.run(0);
    else {
      onFoldStart?.();
      this.run(1);
    }
    return true;
  }

  /** 宿主刚把小球换回条（minimized → compact）：从小球的样子开始放线。from 是小球在视口里的中心，没被拖开就是 null。
   *  options.hold 为 true 时停在 m = 1 的无尾球首帧等桌面窗口揭示，收到 releaseHeldUnfold 后再开始放线。 */
  beginUnfold(from: Point | null, options?: { hold?: boolean }) {
    const hold = options?.hold === true;
    this.collapseHandoffPending = false;
    this.unfoldHeld = hold;
    this.unfoldFrom = from ? [from[0], from[1]] : null;
    this.lastToggle = performance.now();   // 点小球的那一下和紧接着落在条里球上的一下，算一次
    this.ensureSnapshot(true);
    this.m = 1;
    this.dir = 0;
    this.travel = [0, 0];
    this.travelSeg = null;
    // 网页的小球线头是垂着的（钉在原地的那颗也是）：第一帧就从垂着的样子开始，放线时再被拉直。
    // 桌面端小球窗口那边线头收着（endLen 0），不用管
    if (this.snap && this.snap.endLen > 0) {
      const hang = yarnApi()?.SPEC.pose.hang;
      this.ang.t = hang?.angle ?? 52; snapSpring(this.ang);
      this.curl.t = hang?.curl ?? 1; snapSpring(this.curl);
    }
    const els = this.opts.getElements();
    this.syncUnfoldTravelFromBall(els);
    // 刚挂上来的条：字和把手直接藏着，不从「看得见」淡下去（不然放线的头一下能看到一层淡淡的字）
    els?.shell.removeAttribute('data-compact-yarn-handoff');
    els?.shell.setAttribute('data-compact-yarn-from-ball', '');
    this.setContentHidden(true);
    if (hold) {
      els?.shell.setAttribute('data-compact-yarn-rolling', '');
      this.setPhase('unfolding');
      this.unfoldPaintPending = false;
      this.render(performance.now());
      return;
    }
    this.unfoldPaintPending = true;
    this.run(0);
    this.render(performance.now());
  }

  private syncUnfoldTravelFromBall(els: CompactYarnFoldElements | null) {
    this.travel = [0, 0];
    this.travelSeg = null;
    if (!this.unfoldFrom || !els || !this.snap) return;
    // 宿主的小球外框以条里那颗球的球心为中心摆放：比较外框中心和球心
    const r = els.ball.getBoundingClientRect();
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const dx = this.unfoldFrom[0] - cx;
    const dy = this.unfoldFrom[1] - cy;
    if (Math.hypot(dx, dy) > 2) {
      this.travel = [dx, dy];
      this.travelSeg = { from: [dx, dy], m0: 1, m1: 0.7 };
    }
  }

  /** 桌面窗口 bounds 与位置稳定后（仍 opacity:0）：用最终 DOM 重拍展开快照并重画 m = 1 首帧，确保尺寸/球心严丝合缝。 */
  resnapHeldUnfold() {
    if (!this.unfoldHeld || this.disposed) return;
    this.ensureSnapshot(true, { keepRolling: true });
    const els = this.opts.getElements();
    this.syncUnfoldTravelFromBall(els);
    els?.shell.setAttribute('data-compact-yarn-rolling', '');
    this.render(performance.now());
  }

  /** 桌面窗口显形后释放挂起的展开：从 m = 1 无尾球正式开始拉线展开到 m = 0。 */
  releaseHeldUnfold() {
    if (!this.unfoldHeld || this.disposed) return;
    this.unfoldHeld = false;
    this.lastToggle = performance.now();
    this.unfoldPaintPending = true;
    this.run(0);
    this.render(performance.now());
  }

  private clearCollapseHandoffTimer() {
    if (this.collapseHandoffTimer) {
      window.clearTimeout(this.collapseHandoffTimer);
      this.collapseHandoffTimer = 0;
    }
  }

  private armCollapseHandoffTimer() {
    this.clearCollapseHandoffTimer();
    if (typeof window === 'undefined' || this.disposed) return;
    this.collapseHandoffTimer = window.setTimeout(() => {
      this.collapseHandoffTimer = 0;
      if (this.collapseHandoffPending && !this.disposed) {
        this.reset();
      }
    }, COLLAPSE_HANDOFF_FALLBACK_MS);
  }

  /** 桌面端收起到 m = 1 等待外置球窗口上屏接棒期间：钉住无尾球与滚动态，避免中途重排或误触。 */
  setCollapseHandoffPending(pending: boolean) {
    const next = !!pending;
    if (next && !(this.m === 1 && !this.dir && !this.unfoldHeld)) return;
    if (this.collapseHandoffPending === next) return;
    this.collapseHandoffPending = next;
    const els = this.opts.getElements();
    els?.shell.toggleAttribute('data-compact-yarn-handoff', next);
    if (next) {
      this.armCollapseHandoffTimer();
      this.setPhase('handoff');
    } else {
      this.clearCollapseHandoffTimer();
      if (!this.dir) {
        // 解除交接等待时回到 idle（同步移除 data-compact-yarn-phase，解除几何冻结）；
        // 仅在已回到 m = 0 时清除 data-compact-yarn-rolling，若仍静态停在 m = 1 则保留它以维持静态球形外框裁剪样式。
        if (this.m === 0) {
          els?.shell.removeAttribute('data-compact-yarn-rolling');
        }
        this.setPhase('idle');
      }
    }
  }

  hover() {
    if (this.m === 0 && !this.dir && !reducedMotion()) {
      this.hoverT = performance.now();
      this.wake();
    }
  }

  press(on: boolean) {
    this.pressed = on;
    this.wake();
  }

  /** 关窗、切到 full、收成小球以后之类：直接回到条的样子，什么都不留（量好的快照、排着的下一帧也不留，不然动画循环一直空转） */
  reset() {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
    this.m = 0;
    this.dir = 0;
    this.snap = null;
    this.travel = [0, 0];
    this.travelSeg = null;
    this.unfoldPaintPending = false;
    this.unfoldHeld = false;
    this.unfoldFrom = null;
    this.collapseHandoffPending = false;
    this.clearCollapseHandoffTimer();
    this.hoverT = -1;
    this.pressed = false;
    this.dragV = [0, 0];
    this.lastBall = null;
    [this.sq, this.lean].forEach((s) => { s.t = 0; snapSpring(s); });
    this.ang.t = -4; snapSpring(this.ang);
    this.curl.t = 0; snapSpring(this.curl);
    this.clear();
    this.setContentHidden(false);
    this.setPhase('idle');
  }

  private setPhase(next: CompactYarnFoldPhase) {
    if (this.phase === next) return;
    this.phase = next;
    const els = this.opts.getElements();
    if (next === 'idle') {
      els?.shell.removeAttribute('data-compact-yarn-phase');
    } else {
      els?.shell.setAttribute('data-compact-yarn-phase', next);
    }
    this.opts.onRollingChange?.(next);
  }

  /** 挂上（组件的 effect 里调）。React 开发模式会把 effect 装、拆、再装一遍，拆掉以后要能再挂上 */
  attach() {
    this.disposed = false;
    if (this.collapseHandoffPending) {
      this.armCollapseHandoffTimer();
      this.setPhase('handoff');
    } else if (this.unfoldHeld || this.dir < 0) {
      this.setPhase('unfolding');
    } else if (this.dir > 0) {
      this.setPhase('collapsing');
    }
  }

  dispose() {
    this.disposed = true;
    this.clearCollapseHandoffTimer();
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
    // 组件在收起/挂起中途卸载时补发 idle，避免桌面端桥接层一直认为仍在动效中而冻结 relayout；
    // React StrictMode 重挂时 attach() 会按当前状态把阶段恢复回来。
    this.setPhase('idle');
  }

  private setContentHidden(hidden: boolean) {
    if (this.contentHidden === hidden) return;
    this.contentHidden = hidden;
    const els = this.opts.getElements();
    els?.shell.toggleAttribute('data-compact-yarn-folded', hidden);
    if (!hidden) els?.shell.removeAttribute('data-compact-yarn-from-ball');
    this.opts.onContentHidden(hidden);
  }

  private run(target: 0 | 1) {
    if (target === 1 && this.m === 1 && !this.dir) return;
    if (target === 0 && this.m === 0 && !this.dir) return;
    if (!this.snap || (!this.dir && this.m === 0)) this.ensureSnapshot(false);
    if (target === 1) this.setContentHidden(true);
    else if (this.m >= 1) this.sq.v -= 3.2;            // 展开前球先轻轻弹一下
    // 往小球收到一半掉头：点球那一下该收的（她的全文、工具抽屉）已经收了，条放回来就是那以后的样子，
    // 不先长回点球前那么高再缩回去。还在「先收成一行」那一段里就掉头的，原样放回去，钉子拔掉后外框自己走过去
    if (target === 0 && this.dir > 0 && this.snap && this.m >= this.snap.a) this.resnap();
    // 球还在滚回条里的路上就掉头：从眼下的位置接着连续地滚回条里那颗的位置。往小球收就在收到头时到，
    // 宿主按条里那颗球摆小球，交接时不跳；往条放就按原来的节奏，再放三成到
    if (this.travelSeg && this.dir && (target ? 1 : -1) !== this.dir) {
      this.travelSeg = { from: [...this.travel] as Point, m0: this.m, m1: target ? 1 : Math.max(0, this.m - 0.3) };
    }
    this.dir = target ? 1 : -1;
    this.opts.getElements()?.shell.setAttribute('data-compact-yarn-rolling', '');
    this.setPhase(target ? 'collapsing' : 'unfolding');
    if (reducedMotion()) {
      this.m = target;
      const reached = this.step(0);
      this.render(performance.now());
      if (reached !== null) this.done(reached);
    }
    this.wake();
  }

  private ensureSnapshot(fromBall: boolean, options?: { keepRolling?: boolean }) {
    const els = this.opts.getElements();
    if (!els) return;
    const { shell, frame, ball, orb } = els;
    // 量之前把上一段留下的变量清掉，量到的是条本来的样子
    this.clear({ keepRolling: options?.keepRolling });
    // 外框这一刻实际多高、往下伸多少（上一次变高变矮的过渡可能还没走完，取的是走到一半的数）
    const shellStyle = getComputedStyle(shell);
    const pinFrameH = shellStyle.getPropertyValue('--compact-frame-h').trim();
    const pinDown = shellStyle.getPropertyValue('--compact-down').trim();
    const fr = frame.getBoundingClientRect();
    const br = ball.getBoundingClientRect();
    const or = orb?.getBoundingClientRect();
    const Y = yarnApi();
    const spec = Y?.SPEC;
    const tall = fr.height > H + 1;
    const tShell = cssMs(shell, '--nk-t-shell', 1300);
    const tBase = cssMs(shell, '--nk-t-base', 360);
    const scale = cssNum(shell, '--compact-yarn-fold-scale', 0.75);
    const T = tShell * scale + (tall ? tBase : 0);
    const a = tall ? tBase / T : 0.08;
    const desktop = this.opts.desktop();
    const bcx = br.left + br.width / 2;
    const bcy = br.top + br.height / 2;
    const ox = fr.left;
    const oy = bcy + BALL_C;
    const ur = els.under.getBoundingClientRect();
    const tr = els.tail.getBoundingClientRect();
    const barBox = els.icon.getBoundingClientRect().width || 38;
    let endBox = barBox;
    let endOff: Point = [0, 0];
    if (spec) {
      if (desktop) {
        const d = spec.desktop;
        const ballScale = desktopBallFrameScale(shell);
        endBox = (d.bodyVisible / spec.visibleRatio) * ballScale;
        endOff = [(d.bodyCenter[0] - d.frame / 2) * ballScale, (d.bodyCenter[1] - d.frame / 2) * ballScale];
      } else {
        const w = spec.web;
        endBox = w.bodyVisible / spec.visibleRatio;
        endOff = [w.bodyCenter[0] - w.box / 2, w.bodyCenter[1] - w.box / 2];
      }
    }
    this.snap = {
      T,
      a,
      tall,
      openM: tall ? a : a + (1 - a) * OPEN_U,
      W: fr.width,
      frameH: fr.height,
      rowC: bcy - fr.top,
      radius: parseFloat(getComputedStyle(frame).borderTopLeftRadius) || H / 2,
      stroke: parseFloat(getComputedStyle(frame).borderTopWidth) || 1,
      bx: bcx - ox,
      orbX: or && or.width ? or.left + or.width / 2 - ox : fr.width - BALL_C,
      orbR: or && or.width ? or.width / 2 : 21,
      night: cssMs(shell, '--nk-rise-delay', 0) > 0,
      desktop,
      under: [ox - ur.left, oy - ur.top],
      tail: [ox - tr.left, oy - tr.top],
      barBox,
      endBox,
      endOff,
      endLen: desktop ? 0 : 1,
    };
    // 从这一刻到 clear()：外框的盒子归这里管，钉在刚量到的数上（styles.css 的 data-compact-yarn-pinned）。
    // 快照里的 frameH、rowC、under 都是相对这个盒子量的，之后每一帧照着它画；这期间 App.tsx 写上来的新几何
    // （她的全文收回、抽屉收起、行数变了）不改外框，等钉子换位置（resnap）或者拔掉时才生效。
    // 不钉的话外框中途变矮、上沿下移，同一段位移就被算了两遍：线和玻璃掉到球下面。
    if (pinFrameH && pinDown) {
      shell.style.setProperty('--compact-fold-frame-h', pinFrameH);
      shell.style.setProperty('--compact-fold-down', pinDown);
      shell.setAttribute('data-compact-yarn-pinned', '');
    }
    if (fromBall) this.ang.t = spec?.pose.hang.angle ?? 52;
  }

  /** 收放途中把快照连同外框的钉子换到条眼下的样子，画面不动。只在玻璃已经收进一行以内时用：这时球、线、圈
   *  都只跟文字那一行有关，那一行不随外框的高矮挪位置。收放期间外框的几何不走过渡（styles.css），拔掉旧钉子的
   *  那一下量到的就是 App.tsx 眼下的数。 */
  private resnap() {
    const old = this.snap;
    if (!old) return;
    const u = seg(this.m, old.a, 1);
    this.ensureSnapshot(false, { keepRolling: true });
    // 多行的条比一行的多一段「先收成一行」，时长和分段都不一样：进度按「一行 → 线 → 球」那一段对上
    if (this.snap) this.m = u >= 1 ? 1 : this.snap.a + u * (1 - this.snap.a);
    this.render(performance.now());
  }

  private wake() {
    if (this.raf || this.disposed) return;
    this.last = 0;
    this.raf = requestAnimationFrame((t) => this.frame(t));
  }

  private frame(now: number) {
    this.raf = 0;
    if (this.disposed) return;
    // 收放的进度按真实经过的时间走（机器卡、掉帧时也按时长到头）；弹簧按小步算，单帧最多 50ms
    const raw = Math.max(0, (now - (this.last || now)) / 1000);
    this.last = now;
    const reached = this.step(reducedMotion() ? 0 : Math.min(0.05, raw), reducedMotion() ? 0 : Math.min(0.25, raw));
    // 先画完本帧（尤其是 m = 1 的无尾球终帧），再触发 done(1) -> onFolded() 交给宿主接棒，避免末帧未画就卸载
    this.render(now);
    if (this.unfoldPaintPending) {
      this.unfoldPaintPending = false;
      this.opts.onUnfoldPainted?.();
    }
    if (reached !== null) this.done(reached);
    if (!this.settled()) this.raf = requestAnimationFrame((t) => this.frame(t));
  }

  private settled() {
    if (this.unfoldHeld) return true;
    return !this.dir && this.hoverT < 0 && !this.pressed && !this.dragging()
      && atRest(this.sq) && atRest(this.lean) && atRest(this.ang) && atRest(this.curl)
      && (this.m === 1 || (this.m === 0 && !this.snap));
  }

  private dragging() {
    return typeof document !== 'undefined' && document.body.classList.contains('react-chat-window-dragging');
  }

  private step(dt: number, foldDt = dt): 0 | 1 | null {
    const sn = this.snap;
    const red = reducedMotion();
    let reached: 0 | 1 | null = null;
    if (sn && this.dir) {
      this.m = red ? (this.dir > 0 ? 1 : 0) : clamp01(this.m + this.dir * foldDt * 1000 / sn.T);
      if (this.dir < 0 && this.contentHidden && this.m <= sn.openM) this.setContentHidden(false);
      if (this.dir > 0 && this.m >= 1) reached = 1;
      else if (this.dir < 0 && this.m <= 0) reached = 0;
    }
    // 小球被拖开过：前一段里球滚回条里那颗的位置（中途掉头见 run）
    if (sn && this.travelSeg) {
      const seg0 = this.travelSeg;
      const k = seg0.m1 === seg0.m0 ? 1 : smooth(seg(this.m, seg0.m0, seg0.m1));
      this.travel = [seg0.from[0] * (1 - k), seg0.from[1] * (1 - k)];
      if (k >= 1) this.travelSeg = null;
    }
    // 拖动整条：球朝拖的方向倾（条停着、没有收放快照时也算）
    let vx = 0;
    if (this.dragging()) {
      const els = this.opts.getElements();
      const r = els?.ball.getBoundingClientRect();
      const t = performance.now();
      if (r) {
        if (this.lastBall && t > this.lastBall.t) {
          const v = (r.left - this.lastBall.x) / ((t - this.lastBall.t) / 1000);
          this.dragV[0] += (v - this.dragV[0]) * 0.5;
        }
        this.lastBall = { x: r.left, t };
      }
      vx = this.dragV[0];
    } else {
      this.lastBall = null;
      this.dragV[0] *= Math.pow(0.002, dt);
    }
    const Y = yarnApi();
    const hang = this.m >= 0.9 && !(this.dir < 0);
    this.ang.t = (hang ? (Y?.SPEC.pose.hang.angle ?? 52) : -4);
    this.curl.t = hang ? 1 : 0;
    this.lean.t = this.dragging() ? Math.max(-12, Math.min(12, vx * 0.012)) : 0;
    this.sq.t = this.pressed ? 0.11 : 0;
    [this.sq, this.lean, this.ang, this.curl].forEach((s) => { stepSpring(s, dt); if (red) snapSpring(s); });
    if (red) this.hoverT = -1;
    return reached;
  }

  private done(target: 0 | 1) {
    this.dir = 0;
    if (target === 1) {
      // 交给宿主之前把快照和钉子换到条眼下的样子（只剩一颗球，看不出来）：桌面壳在交接这一刻量聊天条的位置和大小，
      // 量到的得是条再放回来时的样子，不是点球前她的全文还展开着、抽屉还开着的样子；
      // 宿主没接、条留在小球的样子时，之后放线也照这份快照放
      this.resnap();
      // 宿主接了就把聊天窗换成小球（这一层随即卸掉或进入交接等待）；没接时条留在静态小球的样子，点它照样展开。
      // 这里把 phase 切回 idle（移除 data-compact-yarn-phase 解除几何冻结），但保留 data-compact-yarn-rolling，
      // 让 styles.css 继续隐藏外框并按 --compact-fold-clip 裁剪玻璃背景，避免退化为空白聊天条。
      const handedOff = this.opts.onFolded();
      if (handedOff === false && !this.collapseHandoffPending) {
        this.setPhase('idle');
      }
    } else {
      this.collapseHandoffPending = false;
      this.clearCollapseHandoffTimer();
      this.clear();
      this.snap = null;
      this.travel = [0, 0];
      this.travelSeg = null;
      this.unfoldFrom = null;
      this.setContentHidden(false);
      this.setPhase('idle');
    }
  }

  /** 把这一段留在条上的东西全部清掉 */
  private clear(options?: { keepRolling?: boolean }) {
    const els = this.opts.getElements();
    if (!els) return;
    const { shell, icon, under, tail } = els;
    ['--compact-fold-clip', '--compact-fold-glass-a', '--compact-fold-orb-a', '--compact-fold-orb-t', '--compact-fold-plus-a',
      '--compact-fold-plus-t', '--compact-fold-ostar-a', '--compact-fold-ostar-s', '--compact-fold-sheen-a', '--compact-fold-sheen-x',
      '--compact-fold-frame-h', '--compact-fold-down']
      .forEach((p) => shell.style.removeProperty(p));
    // 外框的钉子和快照同生同灭（重新量之前也先拔掉，量到的是条眼下真实的盒子）
    shell.removeAttribute('data-compact-yarn-pinned');
    if (!options?.keepRolling) {
      shell.removeAttribute('data-compact-yarn-rolling');
      shell.removeAttribute('data-compact-yarn-handoff');
      shell.removeAttribute('data-compact-yarn-phase');
    }
    icon.style.transform = '';
    under.querySelectorAll('path').forEach((p) => p.removeAttribute('d'));
    tail.querySelectorAll('path').forEach((p) => p.removeAttribute('d'));
  }

  private buildLayers(els: CompactYarnFoldElements) {
    if (this.built && els.under.querySelector('path')) return;
    this.built = true;
    const Y = yarnApi();
    const color = Y?.SPEC.color;
    const mk = (parent: Element, cls: string) => {
      const g = document.createElementNS(SVG_NS, 'g');
      g.setAttribute('class', cls);
      const layers: Array<[string, string, number]> = color
        ? [['edge', color.edge, 1], ['fill', color.fill, 1], ['core', color.core, color.coreOpacity]]
        : [];
      layers.forEach(([name, stroke, opacity]) => {
        const p = document.createElementNS(SVG_NS, 'path');
        p.setAttribute('class', `${cls}-${name}`);
        p.setAttribute('fill', 'none');
        p.setAttribute('stroke', stroke);
        p.setAttribute('stroke-opacity', String(opacity));
        p.setAttribute('stroke-linecap', 'round');
        p.setAttribute('stroke-linejoin', 'round');
        g.appendChild(p);
      });
      parent.appendChild(g);
      return g;
    };
    els.under.textContent = '';
    els.tail.textContent = '';
    const edge = document.createElementNS(SVG_NS, 'path');
    edge.setAttribute('class', 'compact-chat-yarn-fold-edge');
    edge.setAttribute('fill', 'none');
    els.under.appendChild(edge);
    mk(els.under, 'compact-chat-yarn-fold-line');
    mk(els.under, 'compact-chat-yarn-fold-ring');
    mk(els.tail, 'compact-chat-yarn-fold-tail');
  }

  private render(now: number) {
    const els = this.opts.getElements();
    const sn = this.snap;
    if (!els) return;
    this.buildLayers(els);
    const Y = yarnApi();
    // 条停着（m = 0）：只有悬停滚、按住捏、拖着倾
    let hover = 0;
    if (this.hoverT >= 0) {
      const p = (now - this.hoverT) / (cssMs(els.shell, '--nk-t-slow', 560) * 1.7);
      if (p >= 1) this.hoverT = -1;
      else hover = -95 * Math.sin(Math.PI * smooth(p));
    }
    const sx = 1 + this.sq.x;
    const sy = 1 - this.sq.x;
    if (!sn) {
      const box = els.icon.offsetWidth || 38;
      const idle = Math.abs(this.sq.x) < 1e-3 && Math.abs(this.lean.x) < 1e-3 && hover === 0;
      els.icon.style.transform = idle ? '' : `translate(0px, ${((1 - sy) * box / 2).toFixed(2)}px) skewX(${(-this.lean.x).toFixed(2)}deg) scale(${sx.toFixed(4)}, ${sy.toFixed(4)}) rotate(${hover.toFixed(2)}deg)`;
      return;
    }
    const u = seg(this.m, sn.a, 1);
    // ---- 玻璃：先收成一行（多行时），再从一根线上鼓开 / 瘪回去 ----
    const b = smooth(seg(u, 0.44, 0.04));
    const q = smooth(seg(u, 0.9, 0.42));
    const night = sn.night;
    const kEnd = sn.endBox / (Y?.SPEC.unit ?? 52);
    const rLoop = (Y?.R_LOOP ?? 4.3) * kEnd;
    let ga = 1;
    let gw = sn.W;
    let gh = H;
    let orbA = 1;
    let orbS = 1;
    let orbDy = 0;
    let plusA = 1;
    let plusS = 1;
    let ostarA = 0;
    let ostarS = 1;
    let sheenA = 0;
    let sheenX = 0;
    let edgeA = 1;
    if (u > 0) {
      ga = b <= 0 ? 0 : night ? lerp(0.3, 1, smooth(seg(b, 0.2, 0.9))) : lerp(0.5, 1, smooth(seg(b, 0, 0.45)));
      gh = lerp(3, H, b);
      const r = lerp(rLoop, sn.orbR, b);
      const cy = -BALL_C - r * Math.sin(Math.PI / 2 * (1 + smooth(seg(b, 0, 0.5))));
      gw = Math.min(sn.W, sn.orbX + r + 6 * b);
      edgeA = smooth(seg(b, 0.22, 0.62));   // 刚鼓开时玻璃很薄：描边等玻璃有了厚度再显出来，不然和毛线叠成几条平行线
      orbA = seg(b, 0.35, 0.8);
      orbS = r / sn.orbR;
      orbDy = cy + BALL_C;                  // 真的圆钮和线上那个圈同心（不然左边多一个重影）
      plusA = seg(b, 0.55, 0.95);
      plusS = lerp(0.5, 1, smooth(seg(b, 0.55, 1)));
      if (night) {
        const f = seg(u, 0.22, 0);
        ostarA = Math.sin(Math.PI * f);
        ostarS = 0.5 + 0.9 * Math.sin(Math.PI * f);
      } else {
        const f = seg(b, 0.15, 1);
        sheenA = Math.sin(Math.PI * f) * 0.9;
        sheenX = lerp(-25, 125, f);
      }
    }
    // 外框坐标里玻璃的那一块（上、右、下、左），多行时先从整块收到一行
    const tt = sn.tall ? smooth(seg(this.m, 0, sn.a)) : 1;
    const rowTop = sn.rowC - gh / 2;
    const rowBottom = sn.rowC + gh / 2;
    const top = lerp(0, rowTop, tt);
    const bottom = lerp(sn.frameH, rowBottom, tt);
    const radius = lerp(sn.radius, gh / 2, tt);
    const right = lerp(sn.W, gw, tt);
    const s = els.shell.style;
    s.setProperty('--compact-fold-clip', `inset(${top.toFixed(2)}px ${(sn.W - right).toFixed(2)}px ${(sn.frameH - bottom).toFixed(2)}px 0px round ${radius.toFixed(2)}px)`);
    s.setProperty('--compact-fold-glass-a', ga.toFixed(3));
    s.setProperty('--compact-fold-orb-a', orbA.toFixed(3));
    s.setProperty('--compact-fold-orb-t', `translate(0px, ${orbDy.toFixed(2)}px) scale(${orbS.toFixed(4)})`);
    s.setProperty('--compact-fold-plus-a', plusA.toFixed(3));
    s.setProperty('--compact-fold-plus-t', `translate(0px, ${orbDy.toFixed(2)}px) scale(${plusS.toFixed(4)})`);
    s.setProperty('--compact-fold-ostar-a', ostarA.toFixed(3));
    s.setProperty('--compact-fold-ostar-s', ostarS.toFixed(3));
    s.setProperty('--compact-fold-sheen-a', sheenA.toFixed(3));
    s.setProperty('--compact-fold-sheen-x', `${sheenX.toFixed(1)}%`);
    // 描边：和外框原来那条描边同一个位置、同一个粗细（展开到头时两条叠在一起，交接时不跳）
    const edge = els.under.querySelector<SVGPathElement>('.compact-chat-yarn-fold-edge');
    if (edge) {
      const st = sn.stroke;
      const ux = sn.under[0];
      const uy = sn.under[1];
      // fold 坐标：外框上沿在 rowC 上方……换到 under 层：x + ux，y（相对锚线）+ uy；外框上沿相对锚线 = -(rowC + 27)
      const frameTop = -(sn.rowC + BALL_C);
      const x0 = ux + st / 2;
      const y0 = uy + frameTop + top + st / 2;
      const w = Math.max(0, right - st);
      const hgt = Math.max(0, bottom - top - st);
      const rr = Math.max(0, Math.min(radius - st / 2, w / 2, hgt / 2));
      edge.setAttribute('d', hgt <= 0.01 ? '' : roundRect(x0, y0, w, hgt, rr));
      edge.style.strokeOpacity = (edgeA * ga).toFixed(3);
      edge.style.strokeWidth = `${st}px`;
    }
    // ---- 球：大小、位置、转动 ----
    const fbQ = q;
    const dk = 1 - smooth(seg(u, 0.5, 0.1));
    const spin = -720 + 600 * fbQ + 120 * b + hover;
    const box = lerp(sn.barBox, sn.endBox, dk);
    const scaleBody = box / sn.barBox;
    const offX = sn.endOff[0] * dk + this.travel[0];
    const offY = sn.endOff[1] * dk + this.travel[1];
    // 滚回来那一段：按走过的路程多转几圈
    const travelSpin = -Math.hypot(this.travel[0], this.travel[1]) / (box / 2) * 57.3;
    els.icon.style.transform = `translate(${offX.toFixed(2)}px, ${(offY + (1 - sy) * box / 2).toFixed(2)}px) skewX(${(-this.lean.x).toFixed(2)}deg) scale(${(scaleBody * sx).toFixed(4)}, ${(scaleBody * sy).toFixed(4)}) rotate(${(spin + travelSpin).toFixed(2)}deg)`;
    if (!Y) return;
    // ---- 线头 ----
    const unit = Y.SPEC.unit;
    const k = box / unit;
    const ballX = sn.bx + offX;
    const ballY = -BALL_C + offY;
    const tl = Math.tan(-this.lean.x * Math.PI / 180);
    const dy0 = (1 - sy) * box / 2;
    const xf = (p: Point): Point => {
      const dx = p[0] - unit / 2;
      const dy = p[1] - unit / 2;
      return [ballX + k * sx * (dx + tl * dy), ballY + dy0 + k * sy * dy];
    };
    const own = u >= 1;
    const pulling = u > 0 && u < 1;
    const lineG = els.under.querySelector<SVGGElement>('.compact-chat-yarn-fold-line');
    const ringG = els.under.querySelector<SVGGElement>('.compact-chat-yarn-fold-ring');
    const tailG = els.tail.querySelector<SVGGElement>('.compact-chat-yarn-fold-tail');
    const widths = [Y.SPEC.stroke.edge, Y.SPEC.stroke.fill, Y.SPEC.stroke.core];
    const paint = (g: SVGGElement | null, d: string, sw: number, shift: Point) => {
      if (!g) return;
      g.setAttribute('transform', `translate(${shift[0].toFixed(2)} ${shift[1].toFixed(2)})`);
      Array.from(g.children).forEach((el, i) => {
        if (d) el.setAttribute('d', d); else el.removeAttribute('d');
        (el as SVGPathElement).style.strokeWidth = (widths[i] * sw).toFixed(2);
      });
    };
    const restLen = sn.endLen;
    if (own && restLen > 0) {
      const pts = Y.buildTail(restLen, this.ang.x, clamp01(this.curl.x)).map(xf);
      paint(tailG, Y.smoothPath(pts), k, sn.tail);
    } else {
      paint(tailG, '', k, sn.tail);
    }
    if (!pulling) {
      paint(lineG, '', 1, sn.under);
      paint(ringG, '', 1, sn.under);
      return;
    }
    // 拉线头：垂着的线头逐点变成「拉直的线 + 末端的小圈」（同一组点），小圈沿中线拉到右端，再长成圆钮
    const w = smooth(seg(u, 0.97, 0.82));
    const rest = Y.buildTail(restLen, this.ang.x, clamp01(this.curl.x)).map(xf);
    const canon = Y.buildTail(1, Y.SPEC.pose.hang.angle, 1).map(xf);
    let c0x = 0;
    let c0y = 0;
    for (let i = Y.I_LOOP; i < Y.I_END; i += 1) { c0x += canon[i][0]; c0y += canon[i][1]; }
    c0x /= Y.I_END - Y.I_LOOP;
    c0y /= Y.I_END - Y.I_LOOP;
    const r0 = Y.R_LOOP * k;
    const r = lerp(r0, sn.orbR, b);
    const phi = Math.PI / 2 * (1 + smooth(seg(b, 0, 0.5)));
    const cy = b > 0 ? -BALL_C - r * Math.sin(phi) : lerp(c0y, -BALL_C - r0, q);
    const C: Point = [lerp(c0x, sn.orbX, q), cy];
    const P: Point = [C[0] + r * Math.cos(phi), C[1] + r * Math.sin(phi)];
    const S = xf([unit / 2, unit / 2]);
    const dist = Math.hypot(P[0] - S[0], P[1] - S[1]);
    const sag = Math.min(12, 0.2 * dist) * (1 - smooth(seg(q, 0.55, 1))) * (1 - b);
    const K: Point = [(S[0] + P[0]) / 2, (S[1] + P[1]) / 2 + sag];
    const segLoop = Y.I_END - Y.I_LOOP;
    const segEnd = Y.I_LAST - Y.I_END;
    const pull: Point[] = [];
    for (let j = 0; j <= Y.I_LAST; j += 1) {
      if (j <= Y.I_LOOP) {
        const t = j / Y.I_LOOP;
        const a = 1 - t;
        pull.push([a * a * S[0] + 2 * a * t * K[0] + t * t * P[0], a * a * S[1] + 2 * a * t * K[1] + t * t * P[1]]);
      } else if (j <= Y.I_END) {
        const th = phi - 2 * Math.PI * (j - Y.I_LOOP) / segLoop;
        pull.push([C[0] + r * Math.cos(th), C[1] + r * Math.sin(th)]);
      } else {
        const f = (j - Y.I_END) / segEnd;
        const le = 7.5 * k * (1 - q);
        pull.push([P[0] + f * le, P[1] + f * f * 2 * (1 - q)]);
      }
    }
    const pts = pull.map((pp, i) => [lerp(rest[i][0], pp[0], w), lerp(rest[i][1], pp[1], w)] as Point);
    const swPull = lerp(k, 1, w);
    paint(lineG, Y.smoothPath(pts, 0, Y.I_LOOP) + Y.smoothPath(pts, Y.I_END, Y.I_LAST), swPull, sn.under);
    paint(ringG, Y.smoothPath(pts, Y.I_LOOP, Y.I_END), swPull, sn.under);
    if (lineG) lineG.style.opacity = (1 - seg(b, 0.1, 0.55)).toFixed(3);
    if (ringG) ringG.style.opacity = (1 - seg(b, 0.6, 0.95)).toFixed(3);
  }
}

function roundRect(x: number, y: number, w: number, h: number, r: number) {
  return `M${(x + r).toFixed(2)} ${y.toFixed(2)}H${(x + w - r).toFixed(2)}`
    + `A${r.toFixed(2)} ${r.toFixed(2)} 0 0 1 ${(x + w).toFixed(2)} ${(y + r).toFixed(2)}V${(y + h - r).toFixed(2)}`
    + `A${r.toFixed(2)} ${r.toFixed(2)} 0 0 1 ${(x + w - r).toFixed(2)} ${(y + h).toFixed(2)}H${(x + r).toFixed(2)}`
    + `A${r.toFixed(2)} ${r.toFixed(2)} 0 0 1 ${x.toFixed(2)} ${(y + h - r).toFixed(2)}V${(y + r).toFixed(2)}`
    + `A${r.toFixed(2)} ${r.toFixed(2)} 0 0 1 ${(x + r).toFixed(2)} ${y.toFixed(2)}Z`;
}
