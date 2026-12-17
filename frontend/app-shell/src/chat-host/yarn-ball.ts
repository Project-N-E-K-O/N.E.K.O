/**
 * frontend/app-shell/src/chat-host/yarn-ball.ts
 * The chat yarn ball's shared geometry: one ball, one tail shape, used by
 *  - the React compact bar (the ball in the bar and the pull-the-tail fold),
 *  - the host's minimized ball (tail swing, tug on a new reply, tuck in the playground),
 *  - scripts/generate_yarn_ball_assets.py (the static images and the desktop frame strips).
 * The SPEC block between the yarn-spec markers is plain JSON: the asset script reads it
 * from this file, so the drawn tail and the exported images never drift apart.
 *
 * Strictly zero top-level side effects: `window.NekoYarnBall` is only installed
 * when `initYarnBall()` runs (via `initDomain('chat-host-core')` or unit tests).
 */

export type YarnBallPoint = [number, number];

export interface YarnBallPose {
    readonly angle: number;
    readonly curl: number;
}

export interface NekoYarnBallSpec {
    readonly unit: number;
    readonly visibleRatio: number;
    readonly root: { readonly angle: number; readonly radius: number };
    readonly tail: {
        readonly length: number;
        readonly segments: readonly (readonly [number, number])[];
        readonly leadBend: number;
        readonly leadBendUntil: number;
        readonly leadBack: number;
        readonly endBend: number;
    };
    readonly pose: {
        readonly hang: YarnBallPose;
        readonly ground: YarnBallPose;
        readonly straight: YarnBallPose;
    };
    readonly stroke: { readonly edge: number; readonly fill: number; readonly core: number };
    readonly color: {
        readonly edge: string;
        readonly fill: string;
        readonly core: string;
        readonly coreOpacity: number;
    };
    readonly desktop: {
        readonly frame: number;
        readonly bodyCenter: readonly [number, number];
        readonly bodyVisible: number;
    };
    readonly web: {
        readonly box: number;
        readonly bodyCenter: readonly [number, number];
        readonly bodyVisible: number;
        readonly barVisible: number;
    };
    readonly playground: { readonly canvas: number; readonly inset: number };
}

export interface NekoYarnBallApi {
    readonly SPEC: NekoYarnBallSpec;
    readonly ROOT: { readonly x: number; readonly y: number };
    readonly R_LOOP: number;
    readonly I_LOOP: number;
    readonly I_END: number;
    readonly I_LAST: number;
    readonly buildTail: (len: number, angDeg: number, curl: number) => YarnBallPoint[];
    readonly smoothPath: (
        pts: readonly YarnBallPoint[],
        from?: number,
        to?: number | null,
        xf?: ((pt: YarnBallPoint) => YarnBallPoint) | null,
    ) => string;
}

/* yarn-spec:begin */
const SPEC: NekoYarnBallSpec = {
    "unit": 52,
    "visibleRatio": 0.9615,
    "root": { "angle": 0.84, "radius": 23 },
    "tail": {
        "length": 60,
        "segments": [[19, 0.40], [22, 0.45], [7, 0.15]],
        "leadBend": 1.9,
        "leadBendUntil": 0.22,
        "leadBack": -7.6,
        "endBend": 3.3
    },
    "pose": {
        "hang": { "angle": 52, "curl": 1 },
        "ground": { "angle": 4, "curl": 0.5 },
        "straight": { "angle": -4, "curl": 0 }
    },
    "stroke": { "edge": 3.3, "fill": 1.9, "core": 0.7 },
    "color": { "edge": "#4499cb", "fill": "#a6def8", "core": "#effaff", "coreOpacity": 0.85 },
    "desktop": { "frame": 58, "bodyCenter": [23.75, 24.6], "bodyVisible": 42 },
    "web": { "box": 51, "bodyCenter": [20.9, 21.5], "bodyVisible": 37.4, "barVisible": 36.5 },
    "playground": { "canvas": 512, "inset": 62 }
};
/* yarn-spec:end */

const TAIL = SPEC.tail;
const SEGMENTS = TAIL.segments;
const I_LOOP = SEGMENTS[0][0];
const I_END = I_LOOP + SEGMENTS[1][0];
const I_LAST = I_END + SEGMENTS[2][0];
const R_LOOP = TAIL.length * SEGMENTS[1][1] / (2 * Math.PI);
const HALF = SPEC.unit / 2;
const ROOT = {
    x: HALF + SPEC.root.radius * Math.cos(SPEC.root.angle),
    y: HALF + SPEC.root.radius * Math.sin(SPEC.root.angle),
};

/**
 * The tail as a polyline in spec units (body box SPEC.unit square, origin at its top-left).
 * len: 0..1 how much of the tail is out; angDeg: start direction (0 = right, positive = down);
 * curl: 0 = straight, 1 = the resting curl (lead droops, bends back, one loop, a short end).
 * The point count never changes (I_LAST + 1), so two poses can be blended point by point.
 */
export function buildTail(len: number, angDeg: number, curl: number): YarnBallPoint[] {
    const pts: YarnBallPoint[] = [[ROOT.x, ROOT.y]];
    let x = ROOT.x;
    let y = ROOT.y;
    let th = angDeg * Math.PI / 180;
    let u = 0;
    for (let si = 0; si < SEGMENTS.length; si++) {
        const n = SEGMENTS[si][0];
        const du = SEGMENTS[si][1] / n;
        for (let i = 0; i < n; i++) {
            const um = u + du / 2;
            let kap: number;
            if (si === 0) kap = um < TAIL.leadBendUntil ? TAIL.leadBend : TAIL.leadBack;
            else if (si === 1) kap = -2 * Math.PI / SEGMENTS[1][1];
            else kap = TAIL.endBend;
            th += kap * curl * du * len;
            x += Math.cos(th) * TAIL.length * du * len;
            y += Math.sin(th) * TAIL.length * du * len;
            pts.push([x, y]);
            u += du;
        }
    }
    return pts;
}

/** Smooth SVG path through pts[from..to] (quadratic midpoints), each point mapped by xf. */
export function smoothPath(
    pts: readonly YarnBallPoint[],
    from?: number,
    to?: number | null,
    xf?: ((pt: YarnBallPoint) => YarnBallPoint) | null,
): string {
    const startIdx = from || 0;
    const endIdx = to == null ? pts.length - 1 : to;
    const map = typeof xf === 'function' ? xf : null;
    const p = (i: number): YarnBallPoint => (map ? map(pts[i]) : pts[i]);
    const a = p(startIdx);
    let d = 'M' + a[0].toFixed(2) + ' ' + a[1].toFixed(2);
    for (let i = startIdx + 1; i < endIdx; i++) {
        const c = p(i);
        const n = p(i + 1);
        d += 'Q' + c[0].toFixed(2) + ' ' + c[1].toFixed(2) + ' '
            + ((c[0] + n[0]) / 2).toFixed(2) + ' ' + ((c[1] + n[1]) / 2).toFixed(2);
    }
    const l = p(endIdx);
    return d + 'L' + l[0].toFixed(2) + ' ' + l[1].toFixed(2);
}

export const NEKO_YARN_BALL: NekoYarnBallApi = Object.freeze({
    SPEC: SPEC,
    ROOT: ROOT,
    R_LOOP: R_LOOP,
    I_LOOP: I_LOOP,
    I_END: I_END,
    I_LAST: I_LAST,
    buildTail: buildTail,
    smoothPath: smoothPath,
});

export function initYarnBall(
    targetWindow?: Record<string, unknown> | null,
): NekoYarnBallApi {
    const w = (
        targetWindow
        || (typeof window !== 'undefined' ? (window as unknown as Record<string, unknown>) : null)
        || (globalThis as unknown as Record<string, unknown>)
    );
    if (w) {
        w.NekoYarnBall = NEKO_YARN_BALL;
    }
    return NEKO_YARN_BALL;
}

export { SPEC, ROOT, R_LOOP, I_LOOP, I_END, I_LAST };
