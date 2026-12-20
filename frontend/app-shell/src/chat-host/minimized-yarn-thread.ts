/**
 * frontend/app-shell/src/chat-host/minimized-yarn-thread.ts
 * What ties the message bubble to the yarn ball, and how it goes out and comes back.
 *  - day: the ball turns once and pays out yarn, a little star carries the end out, the glass opens
 *    from the star and settles with it; closing folds the glass into the star and reels the yarn in;
 *  - night: a light runs once around the ball, lights a small star, then the gold one, and the glass
 *    lights up from there; closing lets the light fall back into the ball.
 *
 * Nothing runs per frame. Each motion is a function "what it looks like at t milliseconds", sampled into
 * keyframes for element.animate(), so it can be played backwards when the pointer leaves half way.
 * Colors and line widths live in static/css/minimized-chat-message.css (the --nk-yarn* and --nk-chart-*
 * tokens the bar's hanging buttons use), and which of the two is drawn follows --nk-hang-yarn.
 */

type Point = [number, number];
type Frames = Keyframe[];
type Track = [Element, Frames];

export interface YarnThreadCard {
    /** The glass. */
    card: HTMLElement;
    /** What is written on it. */
    content: HTMLElement;
}

export interface YarnThreadLayout {
    side: 'above' | 'below';
    /** Center of the ball, from the host's top left corner. */
    ball: { x: number; y: number };
    ballRadius: number;
    /** Nearest to the ball first. */
    cards: YarnThreadCard[];
    /** A mark sits on the ball's top right: bring the yarn out on the other side of it. */
    avoidMark?: boolean;
}

export interface YarnThreadPlayOptions {
    /** The little star on the ball's shoulder is the one that flies out. */
    fromStar?: boolean;
    /** The ball's picture; it turns while the yarn runs. */
    ball?: HTMLElement | null;
}

/** How it feels. Milliseconds and pixels. */
export const THREAD_FEEL = {
    /** From the ball to the glass. */
    gap: 30,
    /** Between two cards. */
    joint: 13,
    yarn: {
        open: 920,
        close: 430,
        fly: [40, 340],
        /** How far the star overshoots before it settles; more looks more like a throw. */
        overshoot: 46,
        /** How much the yarn waves on its way out. */
        wave: 15,
        glass: [250, 600],
        text: [420, 600],
        second: [520, 800],
        /** Degrees the glass swings around the star after it opened. */
        swing: 4.5,
    },
    chart: {
        open: 900,
        close: 280,
        orbit: [0, 190],
        firstLine: [180, 265],
        secondLine: [265, 350],
        glass: [330, 600],
        second: [430, 700],
        /** The gold rim of the glass fades back to its own color. */
        rim: [450, 900],
    },
} as const;

const SVG_NS = 'http://www.w3.org/2000/svg';
let maskCount = 0;
const YARN_POINTS = 24;

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));
const lerp = (a: number, b: number, k: number) => a + (b - a) * k;
const mix = (a: Point, b: Point, k: number): Point => [lerp(a[0], b[0], k), lerp(a[1], b[1], k)];
const part = (t: number, from: number, to: number) => clamp((t - from) / (to - from), 0, 1);
const within = (t: number, range: readonly number[]) => part(t, range[0], range[1]);
const easeInOut = (k: number) => k * k * (3 - 2 * k);
const easeOut = (k: number) => 1 - Math.pow(1 - k, 3);
const easeIn = (k: number) => k * k * k;
const n2 = (v: number) => v.toFixed(2);
const pathCss = (d: string) => `path("${d}")`;

/** 1 at the start with no speed, a little past 0, then 0: what is let go swings once and stops. */
function settle(k: number, damping = 4.5, turns = 5) {
    if (k <= 0) return 1;
    if (k >= 1) return 0;
    return Math.exp(-damping * k) * (Math.cos(turns * k) + (damping / turns) * Math.sin(turns * k));
}

function bezier(p0: Point, c1: Point, c2: Point, p1: Point): Point[] {
    const points: Point[] = [];
    for (let i = 0; i <= YARN_POINTS; i++) {
        const t = i / YARN_POINTS;
        const u = 1 - t;
        const a = u * u * u;
        const b = 3 * u * u * t;
        const c = 3 * u * t * t;
        const d = t * t * t;
        points.push([a * p0[0] + b * c1[0] + c * c2[0] + d * p1[0], a * p0[1] + b * c1[1] + c * c2[1] + d * p1[1]]);
    }
    return points;
}

function lengthOf(points: readonly Point[]) {
    let total = 0;
    for (let i = 1; i < points.length; i++) {
        total += Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
    }
    return total;
}

const polyline = (points: readonly Point[]) => 'M' + points.map(p => `${n2(p[0])} ${n2(p[1])}`).join('L');

/** The strands across the yarn. Their number never changes: a taut yarn spreads them, a slack one packs them. */
export function strandPaths(points: readonly Point[], count: number) {
    const total = lengthOf(points);
    let light = '';
    let pink = '';
    let walked = 0;
    let placed = 0;
    for (let i = 1; i < points.length && placed < count; i++) {
        const a = points[i - 1];
        const b = points[i];
        const step = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1e-4;
        const angle = Math.atan2(b[1] - a[1], b[0] - a[0]) - 0.95;
        const dx = Math.cos(angle) * 1.5;
        const dy = Math.sin(angle) * 1.5;
        while (placed < count) {
            const at = total * (placed + 0.5) / count;
            if (at > walked + step && i < points.length - 1) break;
            const p = mix(a, b, clamp((at - walked) / step, 0, 1));
            const mark = `M${n2(p[0] - dx)} ${n2(p[1] - dy)}L${n2(p[0] + dx)} ${n2(p[1] + dy)}`;
            if (placed % 7 === 3) pink += mark;
            else light += mark;
            placed++;
        }
        walked += step;
    }
    return { light, pink };
}

/** The four-point star of the style library. */
function starPath(x: number, y: number, r: number) {
    const k = r * 0.2;
    return `M${n2(x)} ${n2(y - r)}Q${n2(x + k)} ${n2(y - k)} ${n2(x + r)} ${n2(y)}`
        + `Q${n2(x + k)} ${n2(y + k)} ${n2(x)} ${n2(y + r)}Q${n2(x - k)} ${n2(y + k)} ${n2(x - r)} ${n2(y)}`
        + `Q${n2(x - k)} ${n2(y - k)} ${n2(x)} ${n2(y - r)}Z`;
}

function sample(total: number, look: (t: number) => Keyframe, perSecond = 60): Frames {
    const count = Math.max(2, Math.round(total * perSecond / 1000));
    const frames: Frames = [];
    for (let i = 0; i <= count; i++) frames.push({ ...look(total * i / count), offset: i / count, easing: 'linear' });
    return frames;
}

export type YarnThread = ReturnType<typeof createYarnThread>;

/** pack: holds the cards; it opens from the star. The drawings go in front of it, inside host. */
export function createYarnThread(host: HTMLElement, pack: HTMLElement) {
    const doc = host.ownerDocument;

    const el = (tag: string, className: string, parent: Element, attributes: Record<string, string | number> = {}) => {
        const node = doc.createElementNS(SVG_NS, tag) as SVGElement;
        if (className) node.setAttribute('class', className);
        for (const name of Object.keys(attributes)) node.setAttribute(name, String(attributes[name]));
        parent.appendChild(node);
        return node;
    };
    const drawing = (className: string, parent: Element) => el('svg', className, parent, {
        width: 1, height: 1, 'aria-hidden': 'true', focusable: 'false',
    });

    let layout: YarnThreadLayout | null = null;
    let drawings: SVGElement[] = [];
    let running: {
        name: 'open' | 'close';
        back: boolean;
        options: YarnThreadPlayOptions;
        animations: Animation[];
        settle: (finished: boolean) => void;
    } | null = null;

    function isYarn() {
        return getComputedStyle(host).getPropertyValue('--nk-hang-yarn').trim() !== 'none';
    }

    function clearRunning(finished: boolean) {
        const was = running;
        running = null;
        for (const animation of was?.animations || []) animation.cancel();
        host.removeAttribute('data-thread-motion');
        was?.settle(finished);
    }

    function measure(current: YarnThreadLayout) {
        const below = current.side === 'below';
        const dir = below ? 1 : -1;
        const rects = current.cards.map(({ card }) => {
            let left = card.offsetLeft;
            let top = card.offsetTop;
            for (let up = card.offsetParent as HTMLElement | null; up && up !== host && host.contains(up); up = up.offsetParent as HTMLElement | null) {
                left += up.offsetLeft;
                top += up.offsetTop;
            }
            return { left, top, right: left + card.offsetWidth, bottom: top + card.offsetHeight };
        });
        const near = rects[0];
        const { x, y } = current.ball;
        const r = current.ballRadius;
        const mark = current.avoidMark === true;
        const star: Point = [
            near.right - near.left > 52 ? clamp(x - (mark ? 10 : 12), near.left + 26, near.right - 26) : (near.left + near.right) / 2,
            below ? near.top : near.bottom,
        ];
        // The yarn starts inside the ball, where the ball covers it.
        const root: Point = [x - 3, y + dir * (r - 8)];
        const nearRoot: Point = mark ? [x - 20, y + dir * (r + 10)] : [x + 13, y + dir * (r + 12)];
        const nearStar: Point = mark ? [8, -dir * 14] : [-4, -dir * 16];
        return { below, dir, rects, star, root, nearRoot, nearStar, x, y, r, mark };
    }

    function draw(next: YarnThreadLayout) {
        for (const node of drawings) node.remove();
        drawings = [];
        layout = next;
        if (!next.cards.length) return null;
        const g = measure(next);
        const [sx, sy] = g.star;
        pack.style.transformOrigin = `${n2(sx)}px ${n2(sy)}px`;

        const yarnDrawing = drawing('neko-minimized-thread-yarn', host);
        // The bubble lies above the ball on the page; cut the ball's disc out so the yarn still comes from behind it.
        const maskId = `neko-minimized-thread-mask-${++maskCount}`;
        const mask = el('mask', '', yarnDrawing, {
            id: maskId, maskUnits: 'userSpaceOnUse', x: n2(g.x - 400), y: n2(g.y - 400), width: 800, height: 800,
        });
        el('rect', '', mask, { x: n2(g.x - 400), y: n2(g.y - 400), width: 800, height: 800, fill: '#fff' });
        el('circle', 'neko-minimized-thread-ball', mask, { cx: n2(g.x), cy: n2(g.y), r: n2(g.r - 0.6) });
        const yarn = el('g', '', yarnDrawing, { mask: `url(#${maskId})` });
        const shade = el('path', 'neko-minimized-thread-shade', yarn, { transform: 'translate(0 2)' });
        const core = el('path', 'neko-minimized-thread-core', yarn);
        const light = el('path', 'neko-minimized-thread-strand', yarn);
        const pink = el('path', 'neko-minimized-thread-strand-pink', yarn);
        const rest = bezier(g.root, g.nearRoot, [sx + g.nearStar[0], sy + g.nearStar[1]], g.star);
        const strands = Math.max(5, Math.round(lengthOf(rest) / 4.4));
        const restStrands = strandPaths(rest, strands);
        shade.setAttribute('d', polyline(rest));
        core.setAttribute('d', polyline(rest));
        light.setAttribute('d', restStrands.light);
        pink.setAttribute('d', restStrands.pink);
        const pin = el('g', 'neko-minimized-thread-pin', yarn);
        el('path', 'neko-minimized-thread-pin-rim', pin, { d: starPath(0, 0, 8.6) });
        el('path', 'neko-minimized-thread-pin-core', pin, { d: starPath(0, 0, 6) });
        pin.style.transform = `translate(${n2(sx)}px, ${n2(sy)}px)`;

        const chart = drawing('neko-minimized-thread-chart', host);
        const side = g.mark ? -1 : 1;
        const from: Point = [g.x + 2 * side, g.y + g.dir * (g.r + 0.5)];
        const mid: Point = [g.x + (g.mark ? -20 : 10), g.y + g.dir * (g.r + (g.mark ? 10 : 14))];
        const firstLine = el('path', 'neko-minimized-thread-line', chart, { d: polyline([from, mid]), pathLength: 1 });
        const secondLine = el('path', 'neko-minimized-thread-line', chart, { d: polyline([mid, g.star]), pathLength: 1 });
        const midStar = el('path', 'neko-minimized-thread-star', chart, { d: starPath(mid[0], mid[1], 5) });
        const dust = ([
            [mid[0] + side * 14, mid[1] - g.dir * 4, 1.1],
            [sx - side * 14, mid[1] + g.dir * 4, 0.9],
            [mid[0] + side * 5, sy - g.dir * 5, 0.8],
        ] as const).map(([cx, cy, r]) => el('circle', 'neko-minimized-thread-dust', chart, { cx: n2(cx), cy: n2(cy), r }));
        const glow = el('circle', 'neko-minimized-thread-glow', chart, { cx: n2(sx), cy: n2(sy), r: 8 });
        const flare = el('circle', 'neko-minimized-thread-flare', chart, { cx: n2(sx), cy: n2(sy), r: 9 });
        const gold = el('g', 'neko-minimized-thread-gold', chart);
        el('path', 'neko-minimized-thread-gold-star', gold, { d: starPath(sx, sy, 9) });
        el('path', 'neko-minimized-thread-gold-core', gold, { d: starPath(sx, sy, 5) });
        const sparks = [-100, -38, 24, 152, 214].map(() => el('path', 'neko-minimized-thread-spark', chart, { d: starPath(0, 0, 2.6) }));
        for (const node of [glow, flare, gold]) node.style.transformOrigin = `${n2(sx)}px ${n2(sy)}px`;
        midStar.style.transformOrigin = `${n2(mid[0])}px ${n2(mid[1])}px`;
        // The light's way: from the ball's shoulder once around its edge, out where the line starts, to the two stars.
        const way: Point[] = [];
        const a0 = g.below ? Math.PI * 0.75 : -Math.PI * 0.75;
        const a1 = Math.atan2(from[1] - g.y, from[0] - g.x);
        const turn = Math.PI * 2;
        const sweep = g.below ? (a1 - a0 + turn * 2) % turn : -((a0 - a1 + turn * 2) % turn);
        for (let i = 0; i <= 28; i++) {
            const a = a0 + sweep * i / 28;
            way.push([g.x + Math.cos(a) * (g.r + 3.5), g.y + Math.sin(a) * (g.r + 3.5)]);
        }
        const orbitLength = lengthOf([...way, from]);
        const firstLength = lengthOf([from, mid]);
        way.push(from, mid, g.star);
        const comet = el('path', 'neko-minimized-thread-comet', chart, { d: polyline(way) });
        const tip = el('path', 'neko-minimized-thread-spark', chart, { d: starPath(0, 0, 5) });

        // Two cards hang together: two short cords between them.
        const cords: SVGElement[] = [];
        for (let i = 1; i < g.rects.length; i++) {
            const a = g.rects[i - 1];
            const b = g.rects[i];
            const y0 = g.below ? a.bottom : a.top;
            const y1 = g.below ? b.top : b.bottom;
            const ys = drawing('neko-minimized-thread-yarn', pack);
            const cs = drawing('neko-minimized-thread-chart', pack);
            drawings.push(ys, cs);
            for (const x of [Math.max(a.left, b.left) + 30, Math.min(a.right, b.right) - 30]) {
                const rope = el('g', '', ys);
                el('path', 'neko-minimized-thread-cord', rope, { d: `M${n2(x)} ${n2(y0)}L${n2(x)} ${n2(y1)}` });
                el('circle', 'neko-minimized-thread-ring', rope, { cx: n2(x), cy: n2(Math.max(y0, y1)), r: 3 });
                el('circle', 'neko-minimized-thread-ring', rope, { cx: n2(x), cy: n2(Math.min(y0, y1)), r: 2.2 });
                const ray = el('g', '', cs);
                el('path', 'neko-minimized-thread-line', ray, { d: `M${n2(x)} ${n2(y0)}L${n2(x)} ${n2(y1)}` });
                el('path', 'neko-minimized-thread-star', ray, { d: starPath(x, Math.max(y0, y1), 4) });
                for (const node of [rope, ray]) {
                    node.style.transformOrigin = `${n2(x)}px ${n2(y0)}px`;
                    cords.push(node);
                }
            }
        }
        drawings.push(yarnDrawing, chart);
        return {
            g, strands, shade, core, light, pink, pin, firstLine, secondLine, mid, midStar, dust, glow, flare, gold,
            sparks, way, wayLength: lengthOf(way), orbitLength, firstLength, comet, tip, cords,
        };
    }

    let scene: ReturnType<typeof draw> = null;

    /** The yarn from the ball to wherever the star is; loose 1: on its way, 0: hanging. */
    function yarnTo(s: NonNullable<typeof scene>, end: Point, loose: number, phase: number) {
        const { root, nearRoot, nearStar } = s.g;
        const dx = end[0] - root[0];
        const dy = end[1] - root[1];
        const length = Math.hypot(dx, dy) || 1;
        const amplitude = THREAD_FEEL.yarn.wave * Math.min(1, length / 46);
        const w1 = Math.sin(phase) * amplitude / length;
        const w2 = Math.sin(phase + 2.2) * amplitude * 0.8 / length;
        const c1: Point = [root[0] + dx * 0.35 - dy * w1, root[1] + dy * 0.35 + dx * w1];
        const c2: Point = [root[0] + dx * 0.72 - dy * w2, root[1] + dy * 0.72 + dx * w2];
        return bezier(root, mix(nearRoot, c1, loose), mix([end[0] + nearStar[0], end[1] + nearStar[1]], c2, loose), end);
    }

    function yarnTracks(s: NonNullable<typeof scene>, name: 'open' | 'close', options: YarnThreadPlayOptions): Track[] {
        const feel = THREAD_FEEL.yarn;
        const total = feel[name];
        const tracks: Track[] = [];
        const track = (node: Element | null | undefined, look: (t: number) => Keyframe, perSecond?: number) => {
            if (node) tracks.push([node, sample(total, look, perSecond)]);
        };
        const { star, root, dir, x, y, rects } = s.g;
        const fromStar = options.fromStar === true;
        const start: Point = fromStar ? [x - 15.9, y - 16] : root;
        const peak: Point = [star[0] + 5, star[1] + dir * feel.overshoot];
        const flying = (t: number): Point => {
            if (t < feel.fly[1]) {
                const k = easeOut(easeInOut(within(t, feel.fly)));
                const p = mix(start, peak, k);
                return [p[0] + Math.sin(Math.PI * k) * (fromStar ? -16 : 15), p[1]];
            }
            return mix(star, peak, settle(part(t, feel.fly[1], feel.open)));
        };
        const reeling = (t: number): Point => {
            const tug = Math.sin(Math.PI * part(t, 0, 190)) * 5;
            const k = easeIn(part(t, 120, 400));
            const p = mix([star[0], star[1] + dir * tug], root, k);
            return [p[0] + Math.sin(Math.PI * k) * 6, p[1]];
        };
        const at = name === 'open' ? flying : reeling;
        const yarnAt = name === 'open'
            ? (t: number) => yarnTo(s, flying(t), 1 - easeInOut(part(t, 300, 640)), 0.4 + t / 72)
            : (t: number) => yarnTo(s, reeling(t), easeInOut(part(t, 60, 200)) * 0.35, 1.2);
        const gone = (t: number) => (name === 'open' ? 1 : 1 - part(t, 385, 410));
        const line = (t: number) => ({ d: pathCss(polyline(yarnAt(t))), opacity: gone(t) }) as Keyframe;
        track(s.shade, line, 30);
        track(s.core, line, 30);
        track(s.light, t => ({ d: pathCss(strandPaths(yarnAt(t), s.strands).light), opacity: gone(t) }) as Keyframe, 30);
        if (s.pink.getAttribute('d')) {
            track(s.pink, t => ({ d: pathCss(strandPaths(yarnAt(t), s.strands).pink), opacity: gone(t) }) as Keyframe, 30);
        }
        const move = (p: Point) => `translate(${n2(p[0])}px, ${n2(p[1])}px)`;
        const drift = (p: Point) => `translate(${n2(p[0] - star[0])}px, ${n2(p[1] - star[1])}px)`;
        if (name === 'open') {
            track(options.ball, t => ({ rotate: `${n2(360 * easeInOut(part(t, 0, 820)))}deg` }));
            track(s.pin, t => {
                const grown = part(t, feel.fly[0], feel.fly[0] + 90);
                const pop = 1 + 0.35 * Math.sin(Math.PI * part(t, 250, 520));
                const size = (fromStar ? 0.72 + 0.28 * grown : 0.3 + 0.7 * grown) * pop;
                return { transform: `${move(at(t))} rotate(${n2(-270 * (1 - easeOut(part(t, feel.fly[0], 640))))}deg) scale(${n2(size)})` };
            });
            const swing = feel.swing * Math.min(1, 300 / (rects[0].right - rects[0].left || 300));
            track(pack, t => ({
                transform: `${drift(at(t))} rotate(${n2(-swing * settle(part(t, feel.glass[0], feel.open), 3.6, 8))}deg) `
                    + `scale(${(0.14 + 0.86 * easeOut(within(t, feel.glass))).toFixed(4)})`,
                opacity: part(t, feel.glass[0], feel.glass[0] + 90),
            }));
            layout!.cards.forEach(({ card, content }, i) => {
                const late = i ? 200 : 0;
                track(content, t => ({ opacity: easeInOut(part(t, feel.text[0] + late, feel.text[1] + late)) }));
                if (i) {
                    track(card, t => ({
                        opacity: part(t, feel.second[0], feel.second[0] + 140),
                        transform: `translateY(${n2(-dir * 16 * (1 - easeOut(within(t, feel.second))))}px)`,
                    }));
                }
            });
            for (const cord of s.cords) {
                track(cord, t => ({
                    opacity: part(t, feel.second[0], feel.second[0] + 60),
                    transform: `scaleY(${n2(easeOut(within(t, feel.second)))})`,
                }));
            }
        } else {
            track(options.ball, t => ({ rotate: `${n2(-360 * easeInOut(part(t, 60, total)))}deg` }));
            track(s.pin, t => ({
                transform: `${move(at(t))} rotate(${n2(200 * easeIn(part(t, 100, 400)))}deg) scale(${n2(1 - 0.6 * part(t, 260, 400))})`,
                opacity: gone(t),
            }));
            track(pack, t => {
                const k = easeInOut(part(t, 50, 250));
                return {
                    transform: `${drift(at(t))} rotate(${n2(-3 * k)}deg) scale(${(1 - 0.88 * k).toFixed(4)})`,
                    opacity: 1 - part(t, 170, 250),
                };
            });
            for (const { content } of layout!.cards) track(content, t => ({ opacity: 1 - part(t, 0, 90) }));
        }
        return tracks;
    }

    function chartTracks(s: NonNullable<typeof scene>, name: 'open' | 'close'): Track[] {
        const feel = THREAD_FEEL.chart;
        const total = feel[name];
        const tracks: Track[] = [];
        const track = (node: Element, look: (t: number) => Keyframe) => { tracks.push([node, sample(total, look)]); };
        const { star, rects, below } = s.g;
        const rest = s.wayLength - s.orbitLength - s.firstLength;
        const pointAt = (distance: number): Point => {
            let walked = 0;
            for (let i = 1; i < s.way.length; i++) {
                const step = Math.hypot(s.way[i][0] - s.way[i - 1][0], s.way[i][1] - s.way[i - 1][1]);
                if (distance <= walked + step || i === s.way.length - 1) {
                    return mix(s.way[i - 1], s.way[i], clamp((distance - walked) / (step || 1), 0, 1));
                }
                walked += step;
            }
            return s.way[0];
        };
        const lit = feel.secondLine[1];
        layout!.cards.forEach(({ card, content }, i) => {
            const rect = rects[i];
            const when = i ? feel.second : feel.glass;
            const from: Point = i ? [clamp(star[0], rect.left + 20, rect.right - 20), below ? rect.top : rect.bottom] : star;
            card.style.setProperty('--thread-x', n2(from[0] - rect.left) + 'px');
            card.style.setProperty('--thread-y', n2(from[1] - rect.top) + 'px');
            const reach = Math.hypot(
                Math.max(Math.abs(from[0] - rect.left), Math.abs(from[0] - rect.right)),
                Math.max(Math.abs(from[1] - rect.top), Math.abs(from[1] - rect.bottom)),
            ) + 130;
            const radius = (k: number) => ({ '--thread-reach': `${n2(reach * k)}px` });
            if (name === 'open') {
                track(card, t => ({
                    ...radius(easeInOut(within(t, when))),
                    '--thread-rim': (1 - easeInOut(within(t, feel.rim))).toFixed(3),
                    opacity: part(t, when[0], when[0] + 30),
                }));
                track(content, t => ({ opacity: easeInOut(part(t, when[0] + 100, when[0] + 270)) }));
            } else {
                track(card, t => ({ ...radius(1 - easeInOut(part(t, 0, 175))), opacity: 1 - part(t, 130, 175) }));
                track(content, t => ({ opacity: 1 - part(t, 0, 80) }));
            }
        });
        if (name === 'open') {
            const walk = (t: number) => {
                if (t < feel.firstLine[0]) return s.orbitLength * Math.pow(part(t, feel.orbit[0], feel.firstLine[0]), 1.35);
                if (t < feel.secondLine[0]) return s.orbitLength + s.firstLength * within(t, feel.firstLine);
                return s.orbitLength + s.firstLength + rest * within(t, feel.secondLine);
            };
            track(s.comet, t => {
                const head = walk(t);
                const tail = Math.min(head, 44) * (1 - part(t, lit - 20, lit + 110));
                return {
                    strokeDasharray: `${n2(Math.max(0, tail))}px ${n2(s.wayLength + 60)}px`,
                    strokeDashoffset: `${n2(tail - head)}px`,
                    opacity: t > lit + 120 ? 0 : 1,
                };
            });
            track(s.tip, t => {
                const p = pointAt(walk(t));
                return { transform: `translate(${n2(p[0])}px, ${n2(p[1])}px) rotate(${n2(t * 0.5)}deg)`, opacity: t < lit ? 1 : 0 };
            });
            for (const [node, range] of [[s.firstLine, feel.firstLine], [s.secondLine, feel.secondLine]] as const) {
                track(node, t => ({ strokeDasharray: `${within(t, range).toFixed(3)} 2`, opacity: t > range[0] ? 1 : 0 }));
            }
            track(s.midStar, t => {
                const k = part(t, feel.firstLine[1] - 12, feel.firstLine[1] + 260);
                return { opacity: k > 0 ? 1 : 0, transform: `scale(${n2(1 + 1.3 * (1 - easeOut(k)))})` };
            });
            track(s.gold, t => {
                const k = part(t, lit - 10, lit + 420);
                const size = k < 0.14 ? 0.4 + 1.6 * k / 0.14 : 2 - easeOut((k - 0.14) / 0.86);
                return { opacity: k > 0 ? 1 : 0, transform: `scale(${n2(size)}) rotate(${n2(45 * (1 - easeOut(k)))}deg)` };
            });
            track(s.glow, t => {
                const k = part(t, lit - 10, lit + 460);
                return { opacity: k > 0 ? 1 : 0, transform: `scale(${n2(k > 0 ? 3.2 - 2.2 * easeOut(k) : 1)})` };
            });
            track(s.flare, t => {
                const k = part(t, lit, lit + 380);
                return { opacity: k > 0 && k < 1 ? 0.85 * (1 - k) : 0, transform: `scale(${n2(0.5 + 2.1 * easeOut(k))})` };
            });
            s.sparks.forEach((spark, i) => {
                const angle = [-100, -38, 24, 152, 214][i] * Math.PI / 180;
                track(spark, t => {
                    const k = part(t, lit + i * 12, lit + 400 + i * 12);
                    const d = 6 + 20 * easeOut(k);
                    return {
                        opacity: k > 0 ? 1 - easeIn(k) : 0,
                        transform: `translate(${n2(star[0] + Math.cos(angle) * d)}px, ${n2(star[1] + Math.sin(angle) * d)}px) scale(${n2(1.1 - 0.6 * k)})`,
                    };
                });
            });
            s.dust.forEach((speck, i) => track(speck, t => ({ opacity: part(t, 330 + i * 90, 400 + i * 90) })));
            for (const cord of s.cords) track(cord, t => ({ opacity: part(t, feel.second[0], feel.second[0] + 70) }));
        } else {
            track(s.gold, t => ({ opacity: 1 - part(t, 100, 135), transform: `scale(${n2(1 - 0.5 * part(t, 90, 135))})` }));
            track(s.glow, t => ({ opacity: 1 - part(t, 80, 140) }));
            track(s.tip, t => {
                const p = pointAt(s.wayLength - (s.wayLength - s.orbitLength) * easeInOut(part(t, 110, 230)));
                return { transform: `translate(${n2(p[0])}px, ${n2(p[1])}px) scale(1.1)`, opacity: t > 105 && t < 236 ? 1 : 0 };
            });
            for (const [node, from, to] of [[s.secondLine, 110, 178], [s.firstLine, 172, 235]] as const) {
                track(node, t => ({ strokeDasharray: `${(1 - part(t, from, to)).toFixed(3)} 2`, opacity: t < to ? 1 : 0 }));
            }
            track(s.midStar, t => ({ opacity: 1 - part(t, 170, 200) }));
            s.dust.forEach((speck, i) => track(speck, t => ({ opacity: 1 - part(t, 20 + i * 25, 80 + i * 25) })));
            for (const cord of s.cords) track(cord, t => ({ opacity: 1 - part(t, 0, 70) }));
        }
        return tracks;
    }

    const rateOf = (name: 'open' | 'close', back: boolean) => (!back ? 1 : name === 'open' ? -1.7 : -1);

    /** Put it in motion from `at` milliseconds on. */
    function start(name: 'open' | 'close', back: boolean, options: YarnThreadPlayOptions, at: number) {
        const yarn = isYarn();
        const duration = (yarn ? THREAD_FEEL.yarn : THREAD_FEEL.chart)[name];
        const tracks = yarn ? yarnTracks(scene!, name, options) : chartTracks(scene!, name);
        host.setAttribute('data-thread-motion', name);
        const animations = tracks.map(([node, frames]) => {
            const animation = node.animate(frames, { duration, fill: 'both' });
            if (back) animation.playbackRate = rateOf(name, back);
            if (at > 0) animation.currentTime = at;
            return animation;
        });
        const current = { name, back, options, animations, settle: (_: boolean) => {} };
        const lead = animations[0];
        lead.onfinish = () => {
            // Turned around right after it arrived: the event of the old direction may still be on its way.
            if (running === current && lead.playState !== 'running') clearRunning(true);
        };
        running = current;
    }

    function finished(): Promise<boolean> {
        const current = running!;
        return new Promise(resolve => {
            current.settle(false);
            current.settle = resolve;
        });
    }

    return {
        /** Draw it hanging still. What was moving goes on from where it was, along the new drawing. */
        layout(next: YarnThreadLayout) {
            const was = running;
            const at = Number(was?.animations[0].currentTime) || 0;
            running = null;
            for (const animation of was?.animations || []) animation.cancel();
            scene = draw(next);
            if (!was) return;
            if (scene) {
                start(was.name, was.back, was.options, at);
                running!.settle = was.settle;
            } else {
                host.removeAttribute('data-thread-motion');
                was.settle(false);
            }
        },
        /** Run `measure` with everything where it hangs still (nothing turned or scaled), then go on as if nothing happened. */
        atRest(measure: () => void) {
            const current = running;
            const times = current?.animations.map(animation => animation.currentTime) || [];
            const rest = current?.name === 'open' ? THREAD_FEEL.yarn.open + THREAD_FEEL.chart.open : 0;
            for (const animation of current?.animations || []) animation.currentTime = rest;
            measure();
            current?.animations.forEach((animation, i) => { animation.currentTime = times[i]; });
        },
        /** The browser can move the drawings (jsdom and very old engines cannot). */
        canPlay() {
            return Boolean(scene && typeof scene.core.animate === 'function');
        },
        /**
         * Go out or come back. Turning around half way plays what is on screen backwards.
         * Resolves true once it got there, false when something else took over.
         */
        play(name: 'open' | 'close', options: YarnThreadPlayOptions = {}): Promise<boolean> {
            if (!scene || !layout) return Promise.resolve(true);
            if (running) {
                // Already on the way there, or on the way back from there: keep going, or turn around.
                const heading = (running.name === 'open') !== running.back ? 'open' : 'close';
                if (heading !== name) {
                    running.back = !running.back;
                    const rate = rateOf(running.name, running.back);
                    for (const animation of running.animations) animation.updatePlaybackRate(rate);
                }
                return finished();
            }
            start(name, false, options, 0);
            return finished();
        },
        moving() {
            return running !== null;
        },
        /** Drop the motion and show the still drawing. */
        stop() {
            clearRunning(false);
        },
    };
}
